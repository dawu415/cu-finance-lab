#!/usr/bin/env python3
"""MCP server for the fake credit union. A thin wrapper over cu_tools.

The role and PII mode come from the environment (CU_ROLE, PII_MODE), which
stands in for mapping a signed-in user's group to a database role.

Written for the MCP Python SDK 2.x (MCPServer). On 1.x, the same code works
with `from mcp.server.fastmcp import FastMCP as MCPServer`.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from cu_tools import Toolbox  # noqa: E402

toolbox = Toolbox()
try:  # tell the client's model what exists, so it does not have to guess names
    _catalog = "\n\n" + toolbox.catalog_text()
except Exception:
    _catalog = ""
server = MCPServer(
    "cu-finance-lab",
    instructions=(
        "Read-only access to a synthetic credit union's reporting database. "
        "Call list_views first. Prefer run_report over query when a saved report fits. "
        "Open loans are those with status 'current' or 'delinquent'. "
        f"You are connected as role {toolbox.role}; PII mode is {toolbox.pii_mode}."
        + _catalog
    ),
)


@server.tool()
def list_views(include: str = "all") -> dict:
    """List the database views you can read and the saved reports you can run, with their parameters. Call this first. include is "all", "views" or "reports"."""
    return toolbox.list_views(include)


@server.tool()
def describe_view(view: str) -> dict:
    """Show the columns of one view (e.g. reporting.v_loans), their types, and which ones are identifiers."""
    return toolbox.describe_view(view)


@server.tool()
def run_report(name: str, params: dict | None = None) -> dict:
    """Run a saved report by name with optional parameters, e.g. {"min_days": 60}. Prefer this over query. File-delivery reports return a receipt (file, row count, columns), not rows."""
    return toolbox.run_report(name, params)


@server.tool()
def query(sql: str) -> dict:
    """Run one read-only SELECT against the reporting views when no saved report fits. Results are row-capped and identifier values may be redacted."""
    return toolbox.query(sql)


@server.tool()
def export_report(name: str, params: dict | None = None, format: str = "xlsx") -> dict:
    """Write a saved report to a csv or xlsx file for people to open. Returns a receipt, never the rows."""
    return toolbox.export_report(name, params, format)


if __name__ == "__main__":
    server.run()
