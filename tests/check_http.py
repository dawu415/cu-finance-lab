#!/usr/bin/env python3
"""Start the MCP server over HTTP and check the things only a shared server has:
a token at the door, identity from the token, receipts that carry no path, and
a server that stays up when the database is not."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cu_tools.remote import RemoteToolbox  # noqa: E402

TOKENS = ROOT / "mcp_server" / "tokens.lab.json"
passed = 0


def ok(cond, what):
    global passed
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        sys.exit(1)
    passed += 1


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def status(url, token=None, method="GET", body=None):
    headers = {"content-type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def start(tmp, **extra):
    port = free_port()
    env = {**os.environ, "MCP_TOKENS_FILE": str(TOKENS), "MCP_PORT": str(port), "CU_EXPORT_RECEIPT": "reference",
           "CU_EXPORT_DIR": str(Path(tmp) / "exports"), "CU_AUDIT_LOG": str(Path(tmp) / "audit.jsonl"), **extra}
    env.pop("MCP_TOKENS", None)
    proc = subprocess.Popen([sys.executable, str(ROOT / "mcp_server" / "server.py"), "--http"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            status(base + "/healthz")
            return proc, base
        except OSError:
            time.sleep(0.25)
    proc.kill()
    sys.exit("the HTTP server did not start")


with tempfile.TemporaryDirectory() as tmp:
    proc, base = start(tmp)
    try:
        url = base + "/mcp"
        ok(status(base + "/healthz")[0] == 200, "health check is open and reports the database up")
        ok(status(url, method="POST", body=b"{}")[0] == 401, "no token: refused with 401")
        ok(status(url, token="not-a-real-token", method="POST", body=b"{}")[0] == 401, "unknown token: refused with 401")
        ok(status(base + "/catalog")[0] == 401, "the catalog is behind the token too")

        ana = RemoteToolbox(url, "lab-analyst-token")
        cole = RemoteToolbox(url, "lab-collections-token")
        cole_allow = RemoteToolbox(url, "lab-collections-allow-token")
        key = json.loads((ROOT / "evals" / "answer_key.json").read_text())

        r = ana.call("run_report", {"name": "delinquency_summary", "params": {"min_days": 60}})
        ok(r["rows"][0]["delinquent_count"] == key["delinq60_count"], "analyst token: report matches the answer key")
        ok(ana.call("list_views", {})["role"] == "analyst_ro", "the role comes from the token, not from the server's environment")
        ok("error" in ana.call("query", {"sql": "SELECT ssn FROM reporting.v_member_pii LIMIT 1"}),
           "analyst token: identified view refused")
        ok("may not run" in ana.call("run_report", {"name": "delinquent_loans_detail"}).get("error", ""),
           "analyst token: the collections report is refused")

        r = cole.call("run_report", {"name": "delinquent_loans_detail", "params": {"min_days": 90}})
        ok(r.get("delivery") == "file" and r["row_count"] == key["delinq90_detail_rows"], "collections token: file written")
        ok("file" not in r and "/" not in r["file_ref"] and str(tmp) not in json.dumps(r),
           "the receipt carries a reference and no path")
        written = Path(tmp) / "exports" / r["file_ref"]
        ok(written.exists() and "Oxenholme" in written.read_text(), "the file on the server side holds the real values")
        ok("block mode" in cole.call("query", {"sql": "SELECT last_name FROM reporting.v_member_pii LIMIT 1"}).get("error", ""),
           "collections token, block mode: ad hoc names refused, with the real reason")
        r = cole_allow.call("query", {"sql": "SELECT last_name FROM reporting.v_member_pii WHERE member_id = 1005"})
        ok(r["rows"][0]["last_name"] == "Oxenholme" and r["identifier_values"] == 1,
           "collections token, allow mode: the name passes and is counted")
        ok("401" in RemoteToolbox(url, "not-a-real-token").call("list_views", {}).get("error", ""),
           "a client with a bad token gets a readable 401")

        ok("reporting.v_loans" in ana.catalog_text(), "catalog endpoint returns the caller's catalog")
        audit = [json.loads(line) for line in (Path(tmp) / "audit.jsonl").read_text().splitlines()]
        ok({"ana", "cole"} <= {a["caller"] for a in audit}, "the audit log records who called, not only which role")
    finally:
        proc.terminate()

    # A shared server must come up, and say what is wrong, when the database is down.
    proc, base = start(tmp, CU_DB_PORT="1")
    try:
        code, body = status(base + "/healthz")
        ok(code == 503 and json.loads(body) == {"server": "up", "database": "down"},
           "database down: the server still starts and the health check says so")
        t0 = time.time()
        r = RemoteToolbox(base + "/mcp", "lab-analyst-token").call("list_views", {})
        ok("error" in r and time.time() - t0 < 15, "database down: a tool call returns an error instead of hanging")
    finally:
        proc.terminate()

print(f"\n{passed}/{passed} HTTP checks passed")
