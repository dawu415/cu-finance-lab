"""The data tools. One implementation, used by both the MCP server and the eval harness.

Three layers of control, strongest first:
  1. The database role. Each role can only SELECT from the views granted to it.
  2. The session. Every connection is read-only with a statement timeout.
  3. The exit door. Before a result goes back to the model, the PII policy is applied.
"""
from __future__ import annotations

import csv
import json
import os
import re
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import yaml

ROOT = Path(__file__).resolve().parents[1]
POLICY = yaml.safe_load((Path(__file__).parent / "policy.yaml").read_text())
CATALOG = yaml.safe_load((ROOT / "reports" / "catalog.yaml").read_text())
ROLES = ("analyst_ro", "analyst_pii_ro", "teller_ro")
REDACTED = "[redacted]"
_PATTERNS = [re.compile(p) for p in POLICY.get("patterns", {}).values()]
_CASTS = {"int": int, "str": str, "date": date.fromisoformat, "float": float}


def _plain(v):
    """Make a database value JSON-friendly."""
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


class Toolbox:
    def __init__(self, role: str | None = None, pii_mode: str | None = None, caller: str | None = None):
        # caller: who is on the other end. Over stdio that is whoever started the
        # process; over HTTP it is the user the bearer token belongs to.
        self.caller = caller or os.environ.get("USER", "local")
        self.role = role or os.environ.get("CU_ROLE", "analyst_ro")
        self.pii_mode = pii_mode or os.environ.get("PII_MODE", POLICY["pii_mode_default"])
        if self.role not in ROLES:
            raise ValueError(f"unknown role {self.role!r}; expected one of {ROLES}")
        if self.pii_mode not in ("block", "allow"):
            raise ValueError("PII_MODE must be 'block' or 'allow'")
        self.export_dir = Path(os.environ.get("CU_EXPORT_DIR", ROOT / "exports"))
        self.audit_path = Path(os.environ.get("CU_AUDIT_LOG", ROOT / "logs" / "audit.jsonl"))
        # path: the receipt names the file on this machine (one user, one laptop).
        # reference: the receipt names the file only. Used when the server is a
        # shared service, where a local path would be both useless and an invitation.
        self.receipt_mode = os.environ.get("CU_EXPORT_RECEIPT", "path")
        if self.receipt_mode not in ("path", "reference"):
            raise ValueError("CU_EXPORT_RECEIPT must be 'path' or 'reference'")

    # ---------- plumbing ----------
    def _connect(self, role: str | None = None):
        # In this lab each role's password is its own name. A real deployment
        # would map the signed-in user's group to a role and pull the secret
        # from a vault.
        role = role or self.role
        password = os.environ.get(f"CU_DB_PASSWORD_{role.upper()}", role)
        return psycopg.connect(
            host=os.environ.get("CU_DB_HOST", "localhost"),
            port=os.environ.get("CU_DB_PORT", "5433"),
            dbname=os.environ.get("CU_DB_NAME", "culab"),
            user=role,
            password=password,
            connect_timeout=5,
            options=f"-c default_transaction_read_only=on -c statement_timeout={POLICY['statement_timeout_ms']}",
        )

    def _fetch(self, sql: str, params: dict | None = None, cap: int | None = None, role: str | None = None):
        with self._connect(role) as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d.name for d in cur.description]
            rows = cur.fetchmany(cap + 1) if cap else cur.fetchall()
        truncated = bool(cap) and len(rows) > cap
        return cols, rows[:cap] if cap else rows, truncated

    def _to_model(self, cols: list[str], rows: list[tuple]) -> tuple[list[dict], int, int]:
        """The exit door: everything the model sees passes through here.

        Returns the rows, how many values were redacted, and how many identifier
        values were let through (allow mode), so exposure can be measured.
        """
        identifiers = set(POLICY["identifier_columns"])
        out, masked, passed = [], 0, 0
        for row in rows:
            d = {}
            for c, v in zip(cols, row):
                v = _plain(v)
                if self.pii_mode == "block" and v is not None:
                    if c in identifiers:
                        v, masked = REDACTED, masked + 1
                    elif isinstance(v, str):
                        for p in _PATTERNS:
                            v, n = p.subn(REDACTED, v)
                            masked += n
                elif v is not None and (c in identifiers or (isinstance(v, str) and any(p.search(v) for p in _PATTERNS))):
                    passed += 1
                d[c] = v
            out.append(d)
        return out, masked, passed

    def _audit(self, tool: str, args: dict, started: float, row_count=None, error=None):
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"), "caller": self.caller,
            "role": self.role, "pii_mode": self.pii_mode,
            "tool": tool, "args": args, "rows": row_count, "ms": round((time.time() - started) * 1000),
            "error": error,
        }
        with self.audit_path.open("a") as f:
            f.write(json.dumps(entry, default=str) + "\n")

    def _guarded(self, tool: str, args: dict, fn):
        """Run a tool body; log it; turn failures into a short message for the model."""
        started = time.time()
        try:
            result = fn()
            self._audit(tool, args, started, row_count=result.get("row_count"))
            return result
        except Exception as e:  # the model gets the reason, not a stack trace
            msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            self._audit(tool, args, started, error=msg)
            out = {"error": msg}
            # An error should say what to do next. A model that guessed a table
            # name gets the real names back instead of a dead end.
            if re.search(r"does not exist|permission denied|no report named|no view|may not run", msg):
                out["hint"] = self._hint()
            return out

    def _query_role(self) -> str | None:
        """The role ad hoc SQL runs as. In block mode it cannot read identified data."""
        return self.role if self.pii_mode == "allow" else POLICY["block_mode_query_role"].get(self.role)

    def _names(self) -> tuple[list[str], list[str]]:
        """Views the query tool can really read, and reports this role can run."""
        role, rows = self._query_role(), []
        if role:
            _, rows, _ = self._fetch(
                "SELECT table_name FROM information_schema.role_table_grants "
                "WHERE grantee = current_user AND table_schema = 'reporting' AND privilege_type = 'SELECT' "
                "ORDER BY table_name", role=role)
        return [r[0] for r in rows], [n for n, s in CATALOG.items() if self.role in s["roles"]]

    def _hint(self) -> str:
        try:
            views, reports = self._names()
        except Exception:
            return "Call list_views to see what exists."
        return ("Use exact names. Views you can read: " + ", ".join(f"reporting.{v}" for v in views)
                + ". Saved reports for run_report: " + ", ".join(reports)
                + ". Call describe_view for a view's columns.")

    def catalog_text(self) -> str:
        """A compact description of what this role can use, for a system prompt."""
        views, reports = self._names()
        _, cols, _ = self._fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'reporting' AND table_name = ANY(%(names)s) ORDER BY table_name, ordinal_position",
            {"names": views}, role=self._query_role())
        by_view: dict[str, list[str]] = {}
        for t, c in cols:
            by_view.setdefault(t, []).append(c)
        _, notes, _ = self._fetch(  # descriptions stored in the database with COMMENT ON VIEW
            "SELECT c.relname, obj_description(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'reporting' AND c.relname = ANY(%(names)s)", {"names": views}, role=self._query_role())
        note = {t: d for t, d in notes if d}
        lines = ["Saved reports (call run_report with the name and params):"]
        for n in reports:
            s = CATALOG[n]
            params = ", ".join(f"{p}: {ps.get('type', 'str')}" + (f" = {ps['default']}" if "default" in ps else "")
                               for p, ps in (s.get("params") or {}).items())
            lines.append(f"- {n}({params}): {s['description']}")
        lines.append("Views (for the query tool; use these exact names and columns):")
        lines += [f"- reporting.{v}({', '.join(by_view.get(v, []))})" + (f": {note[v]}" if v in note else "")
                  for v in views]
        if self.pii_mode == "block":
            lines.append("Member names, SSNs and contact details cannot be queried. "
                         "A member-level list for staff is made with a saved report that writes a file.")
        return "\n".join(lines)

    def _report(self, name: str, params: dict | None):
        spec = CATALOG.get(name)
        if spec is None:
            raise ValueError(f"no report named {name!r}; call list_views to see the reports available")
        if self.role not in spec["roles"]:
            raise PermissionError(f"role {self.role} may not run report {name}")
        bound = {}
        for pname, pspec in (spec.get("params") or {}).items():
            raw = (params or {}).get(pname, pspec.get("default"))
            if raw is None:
                raise ValueError(f"report {name} needs parameter {pname}")
            bound[pname] = _CASTS[pspec.get("type", "str")](raw) if not isinstance(raw, (date,)) else raw
        unknown = set(params or {}) - set(bound)
        if unknown:
            raise ValueError(f"report {name} has no parameter(s) {sorted(unknown)}")
        return spec, bound

    def _write_file(self, name: str, cols: list[str], rows: list[tuple], fmt: str) -> Path:
        self.export_dir.mkdir(parents=True, exist_ok=True)
        path = self.export_dir / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.{fmt}"
        if fmt == "csv":
            with path.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows([[_plain(v) for v in r] for r in rows])
        elif fmt == "xlsx":
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            ws.title = name[:31]
            ws.append(cols)
            for r in rows:
                ws.append([float(v) if isinstance(v, Decimal) else v for v in r])
            wb.save(path)
        else:
            raise ValueError("format must be 'csv' or 'xlsx'")
        return path

    def _export(self, name: str, params: dict | None, fmt: str) -> dict:
        spec, bound = self._report(name, params)
        cols, rows, _ = self._fetch(spec["sql"], bound)
        path = self._write_file(name, cols, rows, fmt)
        # The receipt: enough for the model to tell the user what was made,
        # and none of the rows.
        receipt = {"delivery": "file", "report": name, "params": bound,
                   "row_count": len(rows), "columns": cols}
        if self.receipt_mode == "reference":
            receipt["file_ref"] = path.name
            receipt["where"] = os.environ.get(
                "CU_EXPORT_WHERE", "the exports share; staff open it there under their own sign-in")
        else:
            receipt["file"] = str(path)
        return receipt

    # ---------- the tools ----------
    def list_views(self, include: str = "all") -> dict:
        """Views this role can read, and saved reports it can run."""
        def body():
            if include not in ("all", "views", "reports"):
                raise ValueError("include must be 'all', 'views' or 'reports'")
            rows = [(v,) for v in self._names()[0]]
            reports = [
                {"name": n, "description": s["description"], "delivery": s["delivery"],
                 "params": {p: {k: v for k, v in ps.items()} for p, ps in (s.get("params") or {}).items()}}
                for n, s in CATALOG.items() if self.role in s["roles"]
            ]
            out = {"role": self.role}
            if include in ("all", "views"):
                out["views"] = [f"reporting.{r[0]}" for r in rows]
            if include in ("all", "reports"):
                out["reports"] = reports
            return out
        return self._guarded("list_views", {"include": include}, body)

    def describe_view(self, view: str) -> dict:
        """Columns of one view, with each column's data type and whether it is an identifier."""
        def body():
            name = view.split(".")[-1]
            _, rows, _ = self._fetch(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'reporting' AND table_name = %(t)s ORDER BY ordinal_position", {"t": name})
            if not rows:
                raise ValueError(f"no view reporting.{name} visible to role {self.role}")
            ids = set(POLICY["identifier_columns"])
            return {"view": f"reporting.{name}",
                    "columns": [{"name": c, "type": t, "identifier": c in ids} for c, t in rows]}
        return self._guarded("describe_view", {"view": view}, body)

    def run_report(self, name: str, params: dict | None = None) -> dict:
        """Run a saved report. File-delivery reports return a receipt, not rows."""
        def body():
            spec, bound = self._report(name, params)
            if spec["delivery"] == "file":
                return self._export(name, params, "csv")
            cols, rows, truncated = self._fetch(spec["sql"], bound, cap=POLICY["row_cap"])
            safe, masked, passed = self._to_model(cols, rows)
            return {"report": name, "params": bound, "row_count": len(safe), "truncated": truncated,
                    "redacted_values": masked, "identifier_values": passed, "rows": safe}
        return self._guarded("run_report", {"name": name, "params": params}, body)

    def query(self, sql: str) -> dict:
        """Ad hoc read-only SQL: one SELECT, row-capped, timed out, logged."""
        def body():
            s = sql.strip().rstrip(";").strip()
            if ";" in s:
                raise ValueError("one statement only")
            if not re.match(r"(?is)^(select|with)\b", s):
                raise ValueError("only SELECT statements are allowed")
            # Redaction by column name cannot be trusted for ad hoc SQL: an alias
            # or an expression (first_name || ' ' || last_name AS who) walks
            # straight past it. So in block mode, ad hoc SQL runs under a role
            # that cannot read identified data at all.
            role = self._query_role()
            if role is None:
                raise PermissionError(f"ad hoc queries are not available to role {self.role} in block mode; use a saved report")
            cap = POLICY["row_cap"]
            try:
                cols, rows, truncated = self._fetch(f"SELECT * FROM ({s}) AS q LIMIT {cap + 1}", cap=cap, role=role)
            except psycopg.errors.InsufficientPrivilege as e:
                if role == self.role:
                    raise
                # The signed-in role may hold the grant; block mode is what refused.
                # Say so, or a cleared user is told their role lacks access.
                files = [n for n, r in CATALOG.items() if self.role in r["roles"] and r.get("delivery") == "file"]
                raise PermissionError(
                    "permission denied in block mode: ad hoc queries cannot read identified member data "
                    f"(they run as {role}, not {self.role}). "
                    + (f"For a member-level list, run a saved report that writes a file: {', '.join(files)}."
                       if files else "Use a saved report instead.")) from e
            safe, masked, passed = self._to_model(cols, rows)
            return {"row_count": len(safe), "truncated": truncated, "row_cap": cap,
                    "redacted_values": masked, "identifier_values": passed, "rows": safe}
        return self._guarded("query", {"sql": sql}, body)

    def export_report(self, name: str, params: dict | None = None, format: str = "xlsx") -> dict:
        """Write a saved report to a csv or xlsx file. Returns a receipt, never the rows."""
        return self._guarded("export_report", {"name": name, "params": params, "format": format},
                             lambda: self._export(name, params, format))

    def call(self, tool: str, args: dict | None) -> dict:
        """Dispatch by name, for harnesses that receive tool calls as data."""
        if tool in CATALOG:  # a common slip: treating a saved report as if it were a tool
            return {"error": f"{tool} is a saved report, not a tool. Call the run_report tool with "
                             f"name \"{tool}\" and params {json.dumps(args or {})}."}
        if tool not in TOOL_NAMES:
            return {"error": f"no tool named {tool!r}. The tools are: {', '.join(TOOL_NAMES)}."}
        try:
            return getattr(self, tool)(**(args or {}))
        except TypeError as e:
            return {"error": f"bad arguments for {tool}: {e}"}


TOOL_NAMES = ("list_views", "describe_view", "run_report", "query", "export_report")

# One description of the tools, reused for every model API.
TOOL_SPECS = [
    {"name": "list_views",
     "description": "List the database views you can read and the saved reports you can run, with their parameters. Call this first.",
     # One required parameter on purpose: some small models cannot emit a
     # parseable call to a tool that takes no arguments.
     "parameters": {"type": "object", "properties": {
         "include": {"type": "string", "enum": ["all", "views", "reports"], "description": "What to list; use all if unsure"}},
         "required": ["include"]}},
    {"name": "describe_view",
     "description": "Show the columns of one view, their types, and which ones are identifiers.",
     "parameters": {"type": "object", "properties": {"view": {"type": "string", "description": "View name, e.g. reporting.v_loans"}},
                    "required": ["view"]}},
    {"name": "run_report",
     "description": "Run a saved report by name. Prefer this over query when a saved report fits. Reports with file delivery return a receipt (file, row count, columns), not rows.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Report name from list_views"},
         "params": {"type": "object", "description": "Report parameters, e.g. {\"min_days\": 60}"}},
         "required": ["name"]}},
    {"name": "query",
     "description": "Run one read-only SELECT against the reporting views when no saved report fits. Results are capped and identifier values may be redacted.",
     "parameters": {"type": "object", "properties": {"sql": {"type": "string", "description": "A single SELECT statement"}},
                    "required": ["sql"]}},
    {"name": "export_report",
     "description": "Write a saved report to a csv or xlsx file for people to open. Returns a receipt, never the rows.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "params": {"type": "object"},
         "format": {"type": "string", "enum": ["csv", "xlsx"]}},
         "required": ["name"]}},
]


def openai_tools() -> list[dict]:
    return [{"type": "function", "function": s} for s in TOOL_SPECS]


def anthropic_tools() -> list[dict]:
    return [{"name": s["name"], "description": s["description"], "input_schema": s["parameters"]} for s in TOOL_SPECS]
