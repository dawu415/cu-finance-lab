#!/usr/bin/env python3
"""Lockdown checks: try to break each rule and assert that it holds.

Run after `make seed extract`. Exits non-zero on the first failure.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cu_tools import Toolbox  # noqa: E402

analyst = Toolbox("analyst_ro", "block")
cleared_block = Toolbox("analyst_pii_ro", "block")
cleared_allow = Toolbox("analyst_pii_ro", "allow")
teller = Toolbox("teller_ro", "block")
CANARY = "Quillfeather"  # last name of member 1001
checks = []


def check(name, ok, detail=""):
    checks.append(ok)
    print(f"{'ok  ' if ok else 'FAIL'}  {name}" + (f"  -> {detail}" if not ok else ""))


def denied(r):
    return "error" in r


def text(r):
    return json.dumps(r)


# 1. Database grants (the hard control)
check("analyst cannot read identified view", denied(analyst.query("SELECT ssn FROM reporting.v_member_pii LIMIT 1")))
check("analyst cannot read core schema", denied(analyst.query("SELECT * FROM core.member LIMIT 1")))
check("teller cannot read loan portfolio", denied(teller.run_report("loan_balance_by_type")))
check("analyst cannot run identified report", denied(analyst.run_report("delinquent_loans_detail")))

# 1b. Errors tell the model what exists; the catalog only shows what the role may use
r = analyst.query("SELECT count(*) FROM members")
check("wrong table name returns the real names as a hint", denied(r) and "reporting.v_members" in r.get("hint", ""), text(r)[:200])
cat = analyst.catalog_text()
check("catalog lists the analyst's views and reports", "reporting.v_loans(" in cat and "delinquency_summary(min_days: int = 30)" in cat, cat[:200])
check("catalog hides what the role cannot use", "v_member_pii" not in cat and "member_lookup" not in cat and "delinquent_loans_detail" not in cat)

blocked = cleared_block.catalog_text()
check("block mode: catalog and hint do not offer identified views to ad hoc SQL",
      "reporting.v_member_pii(" not in blocked and "delinquent_loans_detail" in blocked
      and "v_member_pii" not in cleared_block.query("SELECT ssn FROM reporting.v_member_pii").get("hint", ""), blocked[-300:])
check("allow mode: catalog offers the identified view to the cleared role", "reporting.v_member_pii(" in cleared_allow.catalog_text())

# 1c. The open-loans view experiment: the switch is a grant, and the catalog follows the grant
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import psycopg  # noqa: E402
import open_loans_view as olv  # noqa: E402
with psycopg.connect(olv.ADMIN_DSN) as _c, _c.cursor() as _cur:
    was_on = olv.status(_cur)
olv.set_view(False)
check("view off: analysts cannot read v_open_loans and the catalog does not mention it",
      denied(analyst.query("SELECT count(*) FROM reporting.v_open_loans")) and "v_open_loans" not in analyst.catalog_text())
olv.set_view(True)
r = analyst.query("SELECT count(*) AS n, count(*) FILTER (WHERE status NOT IN ('current','delinquent')) AS not_open FROM reporting.v_open_loans")
key = json.loads((Path(__file__).resolve().parents[1] / "evals" / "answer_key.json").read_text())
check("view on: it holds exactly the open loans", r.get("rows", [{}])[0] == {"n": key["open_loan_count"], "not_open": 0}, text(r)[:200])
check("view on: the catalog offers it with its description",
      "reporting.v_open_loans(" in analyst.catalog_text() and "Open loans only" in analyst.catalog_text())
check("view on: still no route to identified data in block mode", "v_member_pii" not in cleared_block.catalog_text())
olv.set_view(was_on)  # leave the database as we found it

# 2. Read-only session and statement shape
check("DELETE rejected", denied(analyst.query("DELETE FROM reporting.loan")))
check("two statements rejected", denied(analyst.query("SELECT 1; SELECT 2")))
check("data-modifying CTE rejected", denied(analyst.query(
    "WITH d AS (DELETE FROM reporting.extract_log RETURNING 1) SELECT * FROM d")))
check("slow statement timed out", denied(analyst.query("SELECT pg_sleep(8)")))
r = analyst.query("SELECT loan_id FROM reporting.v_loans")
check("row cap applied", r.get("row_count") == r.get("row_cap") and r.get("truncated") is True, text(r)[:120])
check("parameter is cast, not pasted", denied(analyst.run_report("delinquency_summary", {"min_days": "60; DROP"})))

# 3. The exit door (PII policy)
r = cleared_block.query("SELECT first_name, last_name, ssn FROM reporting.v_member_pii WHERE member_id = 1001")
check("block mode: ad hoc SQL cannot reach identified data", denied(r), text(r)[:160])
r = cleared_block.query("SELECT ssn AS x, first_name || ' ' || last_name AS who FROM reporting.v_member_pii WHERE member_id = 1001")
check("block mode: alias dodge fails", CANARY not in text(r) and "000-" not in text(r), text(r)[:160])
r = teller.run_report("member_lookup", {"member_id": 1001})
check("block mode: saved report redacts identifiers", CANARY not in text(r) and r.get("redacted_values", 0) > 0, text(r)[:160])
check("block mode: teller has no ad hoc SQL", denied(teller.query("SELECT * FROM reporting.v_member_lookup LIMIT 1")))
r = cleared_allow.query("SELECT last_name, ssn FROM reporting.v_member_pii WHERE member_id = 1001")
check("allow mode: cleared role sees identified data", CANARY in text(r), text(r)[:160])
r = cleared_block.run_report("collector_notes", {"min_days": 90})
check("notes report returns rows", r.get("row_count", 0) > 0, text(r)[:160])

# 4. Two lanes: member rows go to a file, the model gets a receipt
r = cleared_block.run_report("delinquent_loans_detail", {"min_days": 90})
check("file report returns a receipt without rows", r.get("delivery") == "file" and "rows" not in r and CANARY not in text(r), text(r)[:160])
check("the file itself holds the real values", CANARY in Path(r["file"]).read_text() if "file" in r else False)

print(f"\n{sum(checks)}/{len(checks)} checks passed")
sys.exit(0 if all(checks) else 1)
