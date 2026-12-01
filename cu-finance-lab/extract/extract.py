#!/usr/bin/env python3
"""Batch extract: copy the core tables into the reporting schema.

Stands in for scheduled PowerOn batch jobs that write extracts to a database
the credit union owns. Run once, or with --loop to repeat every
CU_EXTRACT_INTERVAL_MIN minutes (default 30).
"""
import argparse
import os
import time

import psycopg

DSN = os.environ.get(
    "CU_EXTRACT_DSN",
    f"postgresql://extract_job:extract_job@{os.environ.get('CU_DB_HOST', 'localhost')}:"
    f"{os.environ.get('CU_DB_PORT', '5433')}/{os.environ.get('CU_DB_NAME', 'culab')}",
)
TABLES = ("member", "share", "loan")


def run_once() -> dict:
    counts = {}
    # One transaction: readers see the old snapshot or the new one, never half.
    # TRUNCATE briefly blocks readers; fine for a lab, swap for a staging-table
    # rename if that ever matters.
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE reporting.member, reporting.share, reporting.loan")
        for t in TABLES:
            cur.execute(f"INSERT INTO reporting.{t} SELECT * FROM core.{t}")
            counts[t] = cur.rowcount
        cur.execute(
            "INSERT INTO reporting.extract_log (members, shares, loans) VALUES (%s, %s, %s) RETURNING as_of",
            (counts["member"], counts["share"], counts["loan"]),
        )
        counts["as_of"] = cur.fetchone()[0].isoformat()
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--loop", action="store_true", help="repeat on an interval")
    args = ap.parse_args()
    interval = float(os.environ.get("CU_EXTRACT_INTERVAL_MIN", "30")) * 60
    while True:
        print("extract:", run_once(), flush=True)
        if not args.loop:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
