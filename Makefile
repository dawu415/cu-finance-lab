PY ?= python3
CLIENT ?= scripted
MODEL ?= scripted
JUDGE ?= rule
ARGS ?=
REPEAT ?= 1
A ?= human
B ?= rule

.PHONY: up down reset seed extract extract-loop check check-http selftest eval mcp http exports-ls exports-get audit golden judge agree trend view-on view-off view-status all

up:            ## start Postgres and the shared MCP server, and wait until both are healthy
	docker compose up -d --wait --build

down:
	docker compose down

reset:         ## throw the database away and start clean
	docker compose down -v

seed:          ## generate the fake credit union into the core schema
	$(PY) gen/generate.py

extract:       ## copy core -> reporting once
	$(PY) extract/extract.py

extract-loop:  ## copy core -> reporting every CU_EXTRACT_INTERVAL_MIN minutes
	$(PY) extract/extract.py --loop

check:         ## lockdown checks, MCP round trip, loop plumbing
	$(PY) tests/check_guards.py
	$(PY) tests/check_mcp.py
	$(PY) tests/check_loops.py
	$(PY) tests/check_judge.py
	$(PY) tests/check_http.py

check-http:    ## the shared-server checks only (starts its own copy on a spare port)
	$(PY) tests/check_http.py

selftest:      ## run the eval tasks with the scripted client (no model)
	$(PY) evals/run_eval.py --client scripted

eval:          ## make eval CLIENT=openai MODEL=nemotron-8b [REPEAT=3] [ARGS="--catalog-in-prompt off"]
	$(PY) evals/run_eval.py --client $(CLIENT) --model $(MODEL) --repeat $(REPEAT) $(ARGS)

golden:        ## build candidate answers and the blind scoring sheet
	$(PY) evals/judge.py candidates
	$(PY) evals/judge.py sheet

judge:         ## make judge JUDGE=rule   |   make judge JUDGE=openai MODEL=nemotron-8b
	$(PY) evals/judge.py judge --judge $(JUDGE) --model $(MODEL)

agree:         ## make agree A=human B=rule
	$(PY) evals/judge.py agree --a $(A) --b $(B)

trend:         ## make trend MODEL=nemotron-8b
	$(PY) evals/trend.py --model $(MODEL)

view-on:       ## experiment: give analysts a view that holds only open loans
	$(PY) experiments/open_loans_view.py on

view-off:      ## back to the original lab
	$(PY) experiments/open_loans_view.py off

view-status:
	$(PY) experiments/open_loans_view.py status

mcp:           ## run the MCP server on stdio (normally the client app starts it)
	$(PY) mcp_server/server.py

http:          ## run the shared MCP server outside Docker, on port 8766 so it does not clash with the container
	MCP_TOKENS_FILE=mcp_server/tokens.lab.json MCP_PORT=8766 CU_EXPORT_RECEIPT=reference $(PY) mcp_server/server.py --http

exports-ls:    ## list files the shared server has written (they live in a volume, not in this folder)
	docker compose exec mcp ls -l /exports

exports-get:   ## make exports-get FILE=delinquent_loans_detail-....csv   (stands in for staff opening the share)
	docker compose cp mcp:/exports/$(FILE) .

audit:         ## last 20 calls the shared server handled, with who made them
	docker compose exec mcp tail -n 20 /logs/audit.jsonl

all: seed extract check selftest
