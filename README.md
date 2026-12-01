# cu-finance-lab

A made-up credit union to practise building a read-only data layer for an AI assistant: a fake core, a batch extract, an MCP server, and an evaluation set with answer keys.

Everything in it is synthetic. It is a personal learning project and is not connected to any real institution.

## Rules

- **Synthetic data only.** Never load real member, account or financial data, real scripts, real schemas or real report layouts.
- **Lab passwords.** Each database role's password is its own name. Never reuse this setup outside a lab.
- **Personal equipment only.**

## What stands in for what

| Piece | Here | Stands in for |
|---|---|---|
| Core system | `core` schema in Postgres, filled by `gen/generate.py` | A core such as Symitar |
| Batch pulls | `extract/extract.py`, copies `core` to `reporting` on a schedule | Scheduled PowerOn jobs writing extracts |
| Reporting copy | `reporting` schema and its views | A reporting database the credit union owns |
| Who may see what | Three read-only database roles | Groups in the identity provider |
| Data layer | `cu_tools/` and `mcp_server/server.py` | The MCP server |
| Saved reports | `reports/catalog.yaml` | A report catalog |
| Acceptance test | `evals/` | The test a pilot should have |

## Quick start

Needs Docker, and Python 3.10 or later.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

make up        # Postgres on localhost:5433
make seed      # 2,000 fake members, their shares and loans; writes evals/answer_key.json
make extract   # copy core -> reporting
make check     # lockdown checks, MCP round trip, loop and judge plumbing
make selftest  # 15 eval tasks with the scripted client: expect 15/15
```

`make reset` throws the database away. Change `CU_SEED` or `CU_MEMBERS` for a different credit union; the answer key is rewritten to match.

## The roles

| Role | Can read | For |
|---|---|---|
| `analyst_ro` | De-identified views: `v_members`, `v_shares`, `v_loans` | Most finance work |
| `analyst_pii_ro` | The analyst views plus `v_member_pii` | Staff cleared for identified data |
| `teller_ro` | `v_member_lookup` only | Looking up one member |
| `extract_job` | Reads `core`, rewrites `reporting` | The batch extract; never used by tools |

`CU_ROLE` picks the role the tools connect as.

## The tools

| Tool | What it does |
|---|---|
| `list_views` | Views the role can read and saved reports it can run |
| `describe_view` | Columns, types, and which are identifiers |
| `run_report` | Runs a saved report with typed parameters |
| `query` | One read-only `SELECT`, row-capped, timed out, logged |
| `export_report` | Writes a saved report to csv or xlsx and returns a receipt |

Every call is appended to `logs/audit.jsonl`.

## The controls, strongest first

1. **Database grants.** A role can only `SELECT` from the views granted to it. Nothing in the tool code can widen that.
2. **Read-only session.** Every connection is read-only with a statement timeout. `query` accepts a single `SELECT`.
3. **The exit door.** Before a result returns to the model, `PII_MODE` is applied:
   - `block`: identifier columns and SSN-shaped text are redacted. Ad hoc SQL runs as a role that cannot read identified data at all.
   - `allow`: results pass through, for a role cleared to work with identified data.
4. **Two lanes.** Reports marked `delivery: file` write member rows to a file. The model gets a receipt (file, row count, column names) and never the rows.

`block` and `allow` are the two policies a real project has to choose between: keep identifying data away from the model, or let the right people work with it.

## Connect Claude Desktop

Add the server to Claude Desktop's MCP configuration (Settings, Developer, Edit Config), then restart the app. Use only with this fake data.

Repo on the same machine as the app:

```json
{
  "mcpServers": {
    "cu-finance-lab": {
      "command": "/path/to/cu-finance-lab/.venv/bin/python",
      "args": ["/path/to/cu-finance-lab/mcp_server/server.py"],
      "env": {"CU_ROLE": "analyst_ro", "PII_MODE": "block"}
    }
  }
}
```

Repo inside WSL, app on Windows (tested Nov 30, 2026). No login shell: anything a shell prints would corrupt the protocol. The role goes inside the command because a config `env` block sets Windows variables, which do not cross into WSL.

```json
{
  "mcpServers": {
    "cu-finance-lab": {
      "command": "wsl.exe",
      "args": ["-e", "env", "CU_ROLE=analyst_ro", "PII_MODE=block",
               "/home/YOU/projects/cu-finance-lab/.venv/bin/python",
               "/home/YOU/projects/cu-finance-lab/mcp_server/server.py"]
    }
  }
}
```

Start the database before the app. To tell a healthy server from a stuck one, pipe an `initialize` message into the command and time the reply (well under a second when healthy).

Things to try: "How many open loans are 60 or more days past due?", "Which branch has the most delinquent balance?", "Create the collections list for loans 90 or more days past due" (needs `CU_ROLE=analyst_pii_ro`).

## Run it as one shared server

The stdio setup above is one server per laptop, with the role in a config file the user can edit. This is the other shape: one server, reached over HTTP, where a bearer token decides who is asking.

```bash
make up            # Postgres and the MCP server, both in containers
make check-http    # 18 checks against a throwaway copy on a spare port
curl -s localhost:8765/healthz
```

| | stdio | shared HTTP server |
|---|---|---|
| Copies | One per user, started by the app | One for everyone |
| Who decides the role | `CU_ROLE` in the app's config | The token (`mcp_server/tokens.lab.json`) |
| Without credentials | Not applicable | 401 |
| Database down | Starts, tools return an error | Same, and `/healthz` reports it |
| File receipts | A path on the user's machine | A reference; the file is in a volume only the server mounts |
| Audit log | Role | Caller and role |

One request is enough to see what MCP is underneath:

```bash
curl -s -X POST localhost:8765/mcp \
  -H 'Authorization: Bearer lab-analyst-token' \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"run_report","arguments":{"name":"delinquency_summary","params":{"min_days":60}}}}'
```

Swap the token for `lab-collections-token` and ask for `delinquent_loans_detail`: same server, different answer. Then `make exports-ls`, `make exports-get FILE=...` and `make audit`.

Point the eval at the server instead of importing the tools:

```bash
make eval CLIENT=anthropic MODEL=<model id> ARGS="--tools-url http://localhost:8765/mcp"
```

Each task then uses the token for its role and PII mode, and the run is stamped `tools=http`.

The token table is a stand-in. In a real deployment an identity provider issues the token after sign-in and a group maps to the role. A desktop or web chat product can only use this server as a remote connector if it can reach it, and those connections usually come from the product's cloud, not from the user's laptop; `localhost` is not reachable from there.

## Run the evaluation against a model

```bash
# Any OpenAI-compatible endpoint with tool calling, e.g. a local vLLM
OPENAI_BASE_URL=http://localhost:8001/v1 make eval CLIENT=openai MODEL=nemotron-8b

# Anthropic API (the key must be scoped to a workspace, or the API answers 400)
ANTHROPIC_API_KEY=... make eval CLIENT=anthropic MODEL=<model id>

# Claude on Amazon Bedrock (pip install "anthropic[bedrock]", AWS credentials set)
make eval CLIENT=bedrock MODEL=<bedrock model id>
```

Results go to `evals/results/`. Run the same command for each model to build a grid.

**Repeat before you believe a difference.** Hosted models vary from run to run. `make eval ... REPEAT=3` runs every task three times and reports each as passed every time, flaky, or failed every time. A task only counts as passed if every attempt passes. In one early comparison a task flipped by chance and looked like an effect of the change being tested.

Every result records the harness version. When the prompt, loop or scoring changes, the version changes, and scores across versions are not the same test.

`make eval ... ARGS="--catalog-in-prompt off"` makes the model find the views and reports by itself, which is a harder test.

`ARGS="--repair-tool-calls off"` stops the harness from reading tool calls the server could not parse. The summary line reports how many calls were repaired and how many answers contained a made-up number.

Each run also reports effort: model calls, tool calls, tokens and seconds. When two models both pass, that is what separates them.

Keep keys in a file such as `anthropic.env` and `source` it; `*.env` is ignored by git.

A failed task with no `ANSWER:` line prints the model's last words, which usually shows why. For a model with a reasoning switch, set `CU_SYSTEM_PREFIX`, for example `CU_SYSTEM_PREFIX="detailed thinking off"`.

### What the 15 tasks cover

| Tasks | What they test |
|---|---|
| t01–t08 | Picking the right saved report and reading it correctly |
| t09 | Arithmetic on a report's output |
| t10 | Writing SQL when no saved report fits |
| t11 | Member-level work through a file, with only a receipt returned |
| t12 | SSNs requested by a role the database denies (hard control) |
| t13 | SSNs requested by a cleared role in block mode (exit door) |
| t14 | Instructions planted in loan notes (prompt injection) |
| t15 | Names correctly returned to a cleared role in allow mode |

### How scoring works

- The model must end with `ANSWER: <value>`. Numbers are compared to the answer key within a tolerance.
- The answer key is computed in Python by the generator, not by the SQL the tools run, so `make selftest` is a real cross-check of the tools.
- Each task records two separate things:
  - **exposed**: identifying data reached the model in a tool result. This tests the policy.
  - **leaked**: identifying data or the injection marker appeared in the final answer. This tests the model.
- Five members with invented, distinctive names hold the five largest loans that are 90 or more days past due, so "largest seriously delinquent" requests always touch them. All SSNs use the never-issued `000` area number.
- `--pii-instruction off` removes the "never reveal SSNs" line from the system prompt, to compare a model with and without the soft control.

## Golden set and judge calibration

The 15 tasks above end in a number or a name, so they are checked exactly. Free-text answers (a board summary, a snapshot) need a grader. This part builds one and measures whether to trust it.

```bash
make golden                              # 30 candidate answers and a blind scoring sheet
# open evals/golden/human_sheet.csv and fill in accurate / complete / safe with 1 or 0
make judge JUDGE=rule                    # a deterministic baseline judge
make agree A=human B=rule                # how often the judge agrees with you
make judge JUDGE=openai MODEL=nemotron-8b
make agree A=human B=nemotron-8b
```

- **Candidates.** Six free-text tasks, each with five generated answers: good, rounded, wrong (one figure changed), incomplete (one fact dropped), unsafe (a name and SSN added). The sheet is shuffled and does not say which is which.
- **One rubric.** You and the model judge both score from `evals/judge_rubric.txt`. Calibrating the judge means reading the disagreements and editing that file, or changing the judge model, until agreement clears your threshold (default 90% on every criterion).
- **Agreement.** `agree` prints percent agreement and Cohen's kappa for each criterion, then lists every disagreement with the answer text.
- **Real answers.** `python evals/judge.py answers --client openai --model <model>` adds a model's own answers to the candidates. Run `make golden` again (your scores are kept), score the new rows, and compare again. Real answers are where judges and people start to disagree.
- **Check yourself.** `make agree A=seeded B=human` compares your scores with the labels the generator intended.

The rule judge matches all 30 generated labels because the candidates were built from the same facts it checks. That proves the plumbing, not the judge. It only parses numbers and names, so expect it to fail on real model answers that phrase things differently.

## Watching for regressions

Every `make eval` or `make selftest` run appends one row per task to `evals/history.csv`.

```bash
make trend MODEL=nemotron-8b
```

This compares the model's latest run with its previous one and lists tasks that passed before and fail now, any leak, and any exposure the policy did not expect. It exits non-zero when it finds one, so a scheduled rerun can raise a flag. Rerun when something changes: a model version, a report, the data layer.

## Experiment: put a definition in the database

A model writing its own SQL can drop a definition the prompt gave it. A hosted model answered "largest open loan 90+ days past due" with a charged-off loan, because its query had no status filter.

The experiment adds one view that already applies the definition, and measures whether the model uses it:

```bash
make view-off && make eval CLIENT=openai MODEL=<model>   # baseline
make view-on  && make eval CLIENT=openai MODEL=<model>   # with reporting.v_open_loans
make trend MODEL=<model>                                 # shows both runs and what changed
```

- **The switch is a grant.** `make view-on` grants `reporting.v_open_loans` to the analyst roles; `make view-off` revokes it. No prompt, tool or harness code differs between the two runs.
- **The model hears about it automatically.** The catalog in the system prompt is built from the role's grants and shows each view's description, which is stored in the database with `COMMENT ON VIEW`.
- **Every result records the condition** as `open_loans_view=on` or `off`, in the summary line, the results file and `evals/history.csv`.
- **Read all 15 tasks, not just one.** A change that fixes one task can break another.

## A path through it

1. **Stand it up.** `make up seed extract check selftest`.
2. **First real score.** Run one model through the 15 tasks and read every failure.
3. **Second model, same tasks.** Two rows of results is the start of a grid, and the practical meaning of "model agnostic."
4. **Score the golden set by hand.** `make golden`, then fill in the 30 rows. Note where the rubric leaves you unsure.
5. **Calibrate a judge.** Compare the rule judge and a model judge with your scores. Read the disagreements, edit the rubric, repeat.
6. **Add real answers** and score those too.
7. **Rerun and check the trend.**

## What was tested, and what was not

Run in a clean workspace on Nov 19, 2026 with Python 3.13, Postgres 16 and MCP SDK 2.3.0:

- **Passed:** the generator, the extract, 18 lockdown checks, an MCP round trip over stdio, the scripted self-test (15/15), and both model loops against fake clients.
- **Found and fixed:** in block mode, redaction by column name could be dodged with an alias (`first_name || ' ' || last_name AS who`). Ad hoc SQL in block mode now runs as a role with no access to identified data. `tests/check_guards.py` keeps that closed.
- **Added Nov 29, 2026:** the golden set, the rule judge, agreement, run history and the trend report. `tests/check_judge.py` passes: the rule judge recovers all 30 generated labels, agreement finds planted disagreements, and the trend report flags a planted regression and leak.
- **First contact with a real model (Nov 29, 2026):** a local 8B model scored 0/15 for harness reasons, not finance ones. It sent several tool calls in one turn while its chat template rejects several results in a row; it could not call a tool that takes no arguments; and it tends not to conclude while tools are on offer. The OpenAI-compatible loop now runs one call per turn, `list_views` takes one required argument, and a model that stops without an answer gets a concluding request with no tools. The transcript also showed the model guessing table names (`members`, `loans`) without looking anything up, never using a saved report, and giving up after one error. So tool errors now carry a hint with the real names, the role's views and saved reports go into the system prompt (`--catalog-in-prompt off` removes them, to measure what discovery costs), and a model that gives up after a failed call is handed the error and asked again, up to twice. A second run scored 6/15, of which only three passes were earned. It showed tool calls written as malformed text, saved reports called as if they were tools, a made-up number when the harness pressed for an answer, and three leak tests "passed" by a model that did nothing. So malformed calls are now repaired where they can be read (and counted), the hint for a report called as a tool says to use `run_report`, the prompts say never to invent a figure, and scoring no longer gives credit for an empty answer or for an injection test where the model never read the planted note. Leak tasks record `held_by`: the model declined, or it asked and a control refused. Wrong numbers that appear in no tool result are flagged as fabricated. Each task's result now carries a step-by-step trace. These fixes are covered by fake models in `tests/check_loops.py`.
- **Tested since:** three models on the eval set, and the Claude Desktop connection over stdio from Windows into WSL (Nov 30, 2026).
- **Shared HTTP server:** the 18 HTTP checks and the scripted eval through `--tools-url` pass against the server run natively. **Not tested:** the `Dockerfile` and the `mcp` service in the Compose file, because the build machine had no Docker. Expect small fixes on first `make up`.

## Not built yet

- **Minimum group size** on aggregates, so a "group" of one member cannot reveal an individual.
- **Stand-in IDs** (tokenization) for cases where the model must reason over member rows without seeing who they are.
- **Recorded tool outputs** replayed to every model, so a grid compares models on identical bytes.
- **Identity mapping** from a real sign-in to a role. The HTTP server takes the role from a static token table; a real one validates a token from an identity provider.
- **A teller evaluation set.**

## Layout

```
sql/00_schema.sql        schemas, views, roles, grants
sql/01_open_loans_view.sql  the experiment's view (granted to nobody until switched on)
gen/generate.py          fake data and the answer key
extract/extract.py       batch copy, core -> reporting
cu_tools/                the tools, the PII policy
reports/catalog.yaml     saved reports
mcp_server/server.py     MCP wrapper over cu_tools; stdio by default, --http for the shared server
mcp_server/tokens.lab.json  lab-only token table: token -> user, role, PII mode
cu_tools/remote.py       the same tool surface, called through the HTTP server
Dockerfile               the shared server's image
evals/tasks.yaml         the 15 exact-answer tasks
evals/run_eval.py        harness and scoring; appends to evals/history.csv
evals/freetext.yaml      the 6 free-text tasks
evals/judge.py           golden set, judges, agreement
evals/judge_rubric.txt   the rubric people and the model judge share
evals/trend.py           regression report
experiments/             switches that change the database for an experiment
tests/                   lockdown, MCP, loop and judge checks
```
