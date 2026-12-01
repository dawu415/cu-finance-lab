"""Call the lab's tools through the shared HTTP server instead of importing them.

Same surface the eval harness uses on a local Toolbox (call, catalog_text), so
a run can be pointed at either. What differs is who decides the role: locally
the harness picks it; here the token does.
"""
from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def _payload(result):
    data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if data is None:
        data = json.loads(result.content[0].text)
    return data.get("result", data) if isinstance(data, dict) else data


class RemoteToolbox:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    async def _call(self, tool: str, args: dict | None):
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
        async with http, Client(streamable_http_client(self.url, http_client=http)) as client:
            return _payload(await client.call_tool(tool, args or {}))

    def call(self, tool: str, args: dict | None) -> dict:
        try:
            return asyncio.run(self._call(tool, args))
        except BaseException as e:  # the model gets a reason it can act on, like any tool error
            while getattr(e, "exceptions", None):  # unwrap task-group wrappers to the real cause
                e = e.exceptions[0]
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            text = str(e).splitlines()[0] if str(e) else "call failed"
            return {"error": self._why() or f"{type(e).__name__}: {text}"}

    def _base(self) -> str:
        return self.url[: -len("/mcp")] if self.url.endswith("/mcp") else self.url

    def _why(self) -> str | None:
        """The MCP client reports a refused request without its status. Ask the server directly."""
        req = urllib.request.Request(self._base() + "/catalog", headers={"Authorization": f"Bearer {self.token}"})
        try:
            urllib.request.urlopen(req, timeout=5).close()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                return "401 from the server: missing or unknown bearer token"
        except OSError:
            return f"cannot reach the server at {self._base()}"
        return None

    def catalog_text(self) -> str:
        req = urllib.request.Request(self._base() + "/catalog", headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read().decode()

    def view_names(self) -> list[str]:
        return [v.split(".")[-1] for v in self.call("list_views", {"include": "views"}).get("views", [])]
