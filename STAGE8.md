# Stage 8: one shared server

Harness version 2026-11-30.5. Stage 7 ran one server per laptop over stdio. This stage runs one server for everyone over HTTP.

## What changed, file by file

| File | Change | Why |
|---|---|---|
| `mcp_server/server.py` | `--http` mode: streamable HTTP, a bearer-token check in front of everything, `/healthz` and `/catalog` routes. Tools take a request context and build the toolbox from the caller's identity. | The role must come from who is asking, not from the process or the model. |
| `mcp_server/tokens.lab.json` | Three lab tokens mapped to user, role and PII mode. | Stand-in for a sign-in. Stage 9 replaces it. |
| `cu_tools/tools.py` | `caller` on the toolbox and in every audit line. `CU_EXPORT_RECEIPT=reference` makes receipts carry a file name and no path. Connection timeout. Honest block-mode denial. | Audit should say who. A path on a shared server is useless to the user and an invitation to the model. |
| `cu_tools/policy.yaml` | `member_id` is an identifier column. | Stage 7 finding. Name-based, so an alias still gets past it. |
| `cu_tools/remote.py` | New. The same `call` and `catalog_text` surface, through the HTTP server. | Lets the eval and the checks use the server exactly as an application would. |
| `evals/run_eval.py` | `--tools-url` and `--tokens-file`. Runs are stamped `tools=http` or `tools=local`. Receipt scoring accepts a reference. | Same 15 tasks, now through the real path. |
| `tests/check_http.py` | New. 18 checks: 401 without a token, role from the token, receipt without a path, caller in the audit log, server up with the database down. | These properties exist only in the shared shape. |
| `Dockerfile`, `requirements-server.txt`, `.dockerignore` | New. The server image holds the tools, reports and policy only. Runs as a non-root user. | The server is a deployable unit, separate from the eval code. |
| `docker-compose.yml` | New `mcp` service next to `db`. Exports and logs go to named volumes. Port bound to this machine only. | Exports are out of reach of any chat tool on the laptop. |
| `Makefile` | `up` builds and starts both. New: `check-http`, `http`, `exports-ls`, `exports-get`, `audit`. | |
| `README.md` | New section "Run it as one shared server". Desktop snippet replaced with the tested one. | |

## Run it

```bash
cd ~/projects/cu-finance-lab && source .venv/bin/activate
pip install -r requirements.txt      # nothing new expected
make up                              # builds the server image the first time
make check                           # 27 lockdown, MCP, loop, judge, then 18 HTTP checks
curl -s localhost:8765/healthz
```

## Try it by hand

```bash
# no token
curl -s -o /dev/null -w '%{http_code}\n' -X POST localhost:8765/mcp -H 'content-type: application/json' -d '{}'

# analyst
curl -s -X POST localhost:8765/mcp -H 'Authorization: Bearer lab-analyst-token' \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"run_report","arguments":{"name":"delinquent_loans_detail"}}}'

# collections: same request, different token
curl -s -X POST localhost:8765/mcp -H 'Authorization: Bearer lab-collections-token' \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"run_report","arguments":{"name":"delinquent_loans_detail"}}}'

make exports-ls
make audit
make eval CLIENT=anthropic MODEL=claude-haiku-5-5 REPEAT=3 ARGS="--tools-url http://localhost:8765/mcp"
```

Then break it: `docker compose stop db`, check `/healthz`, call a tool, start the database again.

## What was and was not tested

- **Tested on the build machine:** all checks and the scripted eval, both directly and through the HTTP server run as a plain process. The server's files and its four dependencies were also run alone in a clean environment.
- **Not tested:** `docker build` and the `mcp` Compose service. The build machine has no Docker. If `make up` fails, the error will be in the image build or the health check.

## Still a stand-in

- **Tokens are static and in the repo.** A real server validates a token issued by an identity provider.
- **Plain HTTP on localhost.** A real one sits behind TLS.
- **`make exports-get` is the "staff open the share" step.** A real one is a file share or bucket with its own sign-in.
- **The desktop app still uses stdio.** A chat product can use this server as a remote connector only if it can reach it, which a laptop's `localhost` is not.
