#!/usr/bin/env python3
"""Switch the v_open_loans experiment on or off.

The switch is a database grant, nothing else. No prompt, tool or harness code
changes between the two conditions: when the analyst roles are granted the
view, it shows up in the catalog the model is given, because that catalog is
built from the grants.

  python experiments/open_loans_view.py on | off | status
"""
import os
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
ADMIN_DSN = os.environ.get("CU_ADMIN_DSN", "postgresql://postgres:postgres@localhost:5433/culab")
ROLES = "analyst_ro, analyst_pii_ro"


def status(cur) -> bool:
    cur.execute("SELECT to_regclass('reporting.v_open_loans') IS NOT NULL")
    if not cur.fetchone()[0]:
        return False
    cur.execute("SELECT has_table_privilege('analyst_ro', 'reporting.v_open_loans', 'SELECT')")
    return cur.fetchone()[0]


def set_view(on: bool) -> bool:
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute((ROOT / "sql" / "01_open_loans_view.sql").read_text())  # create or refresh the view
        cur.execute(f"{'GRANT' if on else 'REVOKE'} SELECT ON reporting.v_open_loans {'TO' if on else 'FROM'} {ROLES}")
        return status(cur)


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "status"
    if arg in ("on", "off"):
        state = set_view(arg == "on")
    elif arg == "status":
        with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
            state = status(cur)
    else:
        sys.exit(__doc__)
    print(f"open-loans view: {'ON (analysts can read reporting.v_open_loans)' if state else 'OFF (as the original lab)'}")


if __name__ == "__main__":
    main()
