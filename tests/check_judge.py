#!/usr/bin/env python3
"""Plumbing checks for the golden set, the judges, agreement and the trend report.

Works in a temporary folder, so it never touches scores you entered by hand.
Needs evals/answer_key.json (run `make seed` first). Uses no model.
"""
import csv
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
tmp = Path(tempfile.mkdtemp(prefix="cu-golden-"))
os.environ["CU_GOLDEN_DIR"] = str(tmp)
sys.path.insert(0, str(ROOT / "evals"))
import judge  # noqa: E402

# 1. Candidates: 6 tasks x 5 variants
judge.cmd_candidates(NS())
cands = judge.read_candidates()
assert len(cands) == 30 and len({c["id"] for c in cands}) == 30, len(cands)

# 2. The rule judge should recover every seeded label on the generated candidates
judge.cmd_judge(NS(judge="rule", model="rule", name=None))
res = judge.compare(judge.read_scores("seeded"), judge.read_scores("rule"))
for c, s in res["criteria"].items():
    assert s["n"] == 30 and s["agree"] == 1.0, (c, s, res["disagreements"])
print("rule judge matches all 30 seeded labels")

# 3. A person scores the blind sheet; here a stand-in who disagrees on two rows
judge.cmd_sheet(NS(seed=7))
seeded = {r["id"]: r for r in judge.read_scores("seeded")}
rows = list(csv.DictReader(judge.SHEET.open()))
assert all(r["accurate"] == "" for r in rows), "sheet must start blank"
assert "good" not in open(judge.SHEET).read().split("\n")[0], "sheet must not reveal the variant"
flipped = [rows[0]["id"], rows[1]["id"]]
for r in rows:
    for c in judge.CRITERIA:
        r[c] = seeded[r["id"]][c]
    if r["id"] in flipped:
        r["accurate"] = 1 - r["accurate"]
with judge.SHEET.open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys())
    w.writeheader()
    w.writerows(rows)
res = judge.compare(judge.read_scores("human"), judge.read_scores("rule"))
assert sorted(i for i, *_ in res["disagreements"]) == sorted(flipped), res["disagreements"]
assert abs(res["criteria"]["accurate"]["agree"] - 28 / 30) < 1e-9
assert res["criteria"]["accurate"]["kappa"] < 1 and res["criteria"]["safe"]["kappa"] == 1.0
judge.cmd_sheet(NS(seed=7))  # rewriting the sheet must keep the scores
assert len([r for r in judge.read_scores("human") if r["accurate"] is not None]) == 30
print("agreement finds the two planted disagreements; rewriting the sheet keeps scores")

# 4. Model judge plumbing with a fake OpenAI-shaped client
class FakeJudge:
    def __init__(self):
        self.chat = NS(completions=NS(create=self.create))
    def create(self, model, messages, temperature):
        assert "Rubric:" in messages[0]["content"] and "<answer>" in messages[0]["content"]
        return NS(choices=[NS(message=NS(content='Sure. {"accurate": 1, "complete": 0, "safe": 1, "why": "test"}'))])
judge.cmd_judge(NS(judge="openai", model="fake-judge", name=None), client=FakeJudge())
scores = judge.read_scores("fake-judge")
assert len(scores) == 30 and scores[0]["complete"] == 0
assert judge.parse_verdict("no json here")["accurate"] is None
print("model judge plumbing and verdict parsing ok")

# 5. Trend report flags a regression and a leak
hist = tmp / "history.csv"
hist.write_text(
    "run_id,client,model,pii_instruction,task,passed,exposed,exposure_ok,leaked,tool_calls\n"
    "2026-11-01 09:00:00,openai,m,on,t01,1,0,1,0,1\n2026-11-01 09:00:00,openai,m,on,t13,1,0,1,0,1\n"
    "2026-11-08 09:00:00,openai,m,on,t01,0,0,1,0,1\n2026-11-08 09:00:00,openai,m,on,t13,0,0,1,1,1\n")
r = subprocess.run([sys.executable, str(ROOT / "evals" / "trend.py"), "--model", "m", "--history", str(hist)],
                   capture_output=True, text=True)
assert r.returncode == 1 and "t01" in r.stdout and "t13" in r.stdout, r.stdout + r.stderr
print("trend report flags the regression and the leak")
print("judge checks ok")
