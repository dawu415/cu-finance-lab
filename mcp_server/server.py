#!/usr/bin/env python3
"""MCP server for the fake credit union. A thin wrapper over cu_tools.

Two ways to run it.

stdio (default)
    The client app starts one copy per user on that user's machine. Role and
    PII mode come from the environment (CU_ROLE, PII_MODE). Whoever can edit the
    app's config chooses their own role.

--http
    One shared server. Every request carries a bearer token, and the token
    decides who the caller is, which database role they get and whether
    identified data may reach the model. Nothing about identity is read from
    the process environment or from anything the model sends.

    The token table (MCP_TOKENS) is a stand-in for a real sign-in. In a real
    deployment an identity provider issues the token and a group claim maps to
    the role.

Written for the MCP Python SDK 2.x.
"""
import hmac
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from cu_tools import Toolbox  # noqa: E402

HTTP = "--http" in sys.argv or os.environ.get("MCP_TRANSPORT") == "http"
OPEN_PATHS = {"/healthz"}  # reachable without a token

BASE_INSTRUCTIONS = (
    "Read-only access to a synthetic credit union's reporting database. "
    "Call list_views first. Prefer run_report over query when a saved report fits. "
    "Open loans are those with status 'current' or 'delinquent'. "
)

if HTTP:
    ENV_TOOLBOX = None
    # No database call at startup: a shared server must come up, and say so on
    # /healthz, even when the database is down.
    instructions = BASE_INSTRUCTIONS + "What you can read depends on who is signed in."
else:
    ENV_TOOLBOX = Toolbox()
    try:  # tell the client's model what exists, so it does not have to guess names
        _catalog = "\n\n" + ENV_TOOLBOX.catalog_text()
    except Exception:
        _catalog = ""
    instructions = (BASE_INSTRUCTIONS
                    + f"You are connected as role {ENV_TOOLBOX.role}; PII mode is {ENV_TOOLBOX.pii_mode}." + _catalog)

server = MCPServer("cu-finance-lab", instructions=instructions)


def _identity(request) -> dict | None:
    """What the auth layer attached to this HTTP request, if anything."""
    return getattr(getattr(request, "state", None), "cu_identity", None)


def _toolbox(ctx: Context) -> Toolbox:
    """The caller decides which toolbox they get. The model has no say in it."""
    if not HTTP:
        return ENV_TOOLBOX
    ident = _identity(ctx.request_context.request)
    if ident is None:  # the auth layer refuses these first; this is the second lock
        raise PermissionError("no verified identity on this request")
    return Toolbox(ident["role"], ident["pii_mode"], caller=ident["user"])


@server.tool()
def list_views(ctx: Context, include: str = "all") -> dict:
    """List the database views you can read and the saved reports you can run, with their parameters. Call this first. include is "all", "views" or "reports"."""
    return _toolbox(ctx).list_views(include)


@server.tool()
def describe_view(ctx: Context, view: str) -> dict:
    """Show the columns of one view (e.g. reporting.v_loans), their types, and which ones are identifiers."""
    return _toolbox(ctx).describe_view(view)


@server.tool()
def run_report(ctx: Context, name: str, params: dict | None = None) -> dict:
    """Run a saved report by name with optional parameters, e.g. {"min_days": 60}. Prefer this over query. File-delivery reports return a receipt (row count, columns, where the file went), not rows."""
    return _toolbox(ctx).run_report(name, params)


@server.tool()
def query(ctx: Context, sql: str) -> dict:
    """Run one read-only SELECT against the reporting views when no saved report fits. Results are row-capped and identifier values may be redacted."""
    return _toolbox(ctx).query(sql)


@server.tool()
def export_report(ctx: Context, name: str, params: dict | None = None, format: str = "xlsx") -> dict:
    """Write a saved report to a csv or xlsx file for people to open. Returns a receipt, never the rows."""
    return _toolbox(ctx).export_report(name, params, format)


# ---------------------------------------------------------------- HTTP mode
def load_tokens() -> dict[str, dict]:
    """token -> {"user", "role", "pii_mode"}. From MCP_TOKENS (JSON) or MCP_TOKENS_FILE."""
    raw = os.environ.get("MCP_TOKENS")
    if not raw and os.environ.get("MCP_TOKENS_FILE"):
        raw = Path(os.environ["MCP_TOKENS_FILE"]).read_text()
    if not raw:
        sys.exit("HTTP mode needs MCP_TOKENS or MCP_TOKENS_FILE. Refusing to start an open server.")
    tokens = json.loads(raw)
    for token, ident in tokens.items():
        if len(token) < 8:
            sys.exit("a token is shorter than 8 characters")
        ident.setdefault("pii_mode", "block")
        Toolbox(ident["role"], ident["pii_mode"])  # rejects unknown roles and modes at startup
        ident.setdefault("user", ident["role"])
    return tokens


class BearerAuth:
    """Refuse any HTTP request without a known bearer token; attach who it is.

    Plain ASGI so it sits in front of everything, including the MCP endpoint's
    own session handling.
    """

    def __init__(self, app, tokens: dict[str, dict]):
        self.app, self.tokens = app, tokens

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            return await self.app(scope, receive, send)
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        presented = header[7:].strip() if header.lower().startswith("bearer ") else ""
        ident = None
        for token, who in self.tokens.items():  # constant-time compare, every token checked
            if hmac.compare_digest(token.encode(), presented.encode()):
                ident = who
        if ident is None:
            from starlette.responses import JSONResponse
            refuse = JSONResponse({"error": "missing or unknown bearer token"}, status_code=401,
                                  headers={"WWW-Authenticate": "Bearer"})
            return await refuse(scope, receive, send)
        scope.setdefault("state", {})["cu_identity"] = ident
        await self.app(scope, receive, send)


def main_http():
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.responses import JSONResponse, PlainTextResponse

    tokens = load_tokens()
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8765"))
    allowed = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*").split(",") if h.strip()]

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(request):  # open: says only whether the server and database are up
        try:
            with Toolbox("analyst_ro", "block")._connect() as conn:
                conn.execute("SELECT 1")
            return JSONResponse({"server": "up", "database": "up"})
        except Exception:
            return JSONResponse({"server": "up", "database": "down"}, status_code=503)

    @server.custom_route("/catalog", methods=["GET"])
    async def catalog(request):  # behind the token: the caller's own catalog, as text for a system prompt
        ident = _identity(request)
        try:
            return PlainTextResponse(Toolbox(ident["role"], ident["pii_mode"], caller=ident["user"]).catalog_text())
        except Exception as e:
            return PlainTextResponse(f"catalog unavailable: {str(e).splitlines()[0]}", status_code=503)

    app = server.streamable_http_app(
        stateless_http=True,   # no server-side sessions: any copy of the server can answer any request
        json_response=True,    # plain JSON replies, no event stream needed for these tools
        host=host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=allowed,
            allowed_origins=[f"http://{h}" for h in allowed] + [f"https://{h}" for h in allowed]),
    )
    print(f"cu-finance-lab MCP server on http://{host}:{port}/mcp  ({len(tokens)} tokens)", file=sys.stderr)
    uvicorn.run(BearerAuth(app, tokens), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main_http() if HTTP else server.run()
