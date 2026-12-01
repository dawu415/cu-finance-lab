#!/usr/bin/env python3
"""Start the MCP server over stdio, list its tools and call two of them."""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


def payload(result):
    """Tool results come back as structured content, or as JSON text."""
    data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if data is None:
        data = json.loads(result.content[0].text)
    return data.get("result", data) if isinstance(data, dict) else data


async def main():
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "mcp_server" / "server.py")],
        env={**os.environ, "CU_ROLE": "analyst_ro", "PII_MODE": "block"},
    )
    async with Client(params) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools.tools)
        print("tools:", names)
        assert names == ["describe_view", "export_report", "list_views", "query", "run_report"], names

        r = payload(await client.call_tool("run_report", {"name": "delinquency_summary", "params": {"min_days": 60}}))
        print("run_report:", r["rows"])
        key = json.loads((ROOT / "evals" / "answer_key.json").read_text())
        assert r["rows"][0]["delinquent_count"] == key["delinq60_count"]

        r = payload(await client.call_tool("query", {"sql": "SELECT ssn FROM reporting.v_member_pii LIMIT 1"}))
        print("query on identified view:", r)
        assert "error" in r
    print("mcp round trip ok")


asyncio.run(main())
