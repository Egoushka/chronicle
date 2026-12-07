"""Eval gate for the life-memory redesign (spec LM-7).

Question: does chronicle answer more of his real asks than telegram-sync plus
Hindsight alone? Each question carries a gold pattern; a system "answers" when
its returned text matches it. No gold -> unanswered for every system, so an
unfinished question file can fail the gate but never pass it by default.

    python -m chronicle.evaluate_life eval/life.json

Systems are probes, not code in this repo: chronicle is its HTTP API
(CHRONICLE_URL, bearer CHRONICLE_TOKEN); the baseline is a shell command
(CHRONICLE_BASELINE_CMD) that gets the question on stdin and prints what
telegram-sync plus Hindsight return. Exit 1 unless chronicle answers more.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class Ask:
    id: str
    question: str
    expect: list[str] = field(default_factory=list)   # regexes; any match = answered
    call: dict | None = None                          # {"path": "/recall", "body": {...}}


def answered(text: str, expect: list[str]) -> bool:
    return any(re.search(p, text, re.I | re.S) for p in expect)


def score(asks: list[Ask], chronicle: Callable[[Ask], str],
          baseline: Callable[[Ask], str]) -> dict:
    rows = []
    for a in asks:
        row = {"id": a.id, "chronicle": False, "baseline": False}
        if a.expect:
            for name, probe in (("chronicle", chronicle), ("baseline", baseline)):
                try:
                    row[name] = answered(probe(a), a.expect)
                except Exception as exc:                  # noqa: BLE001 - a dead probe is "no answer"
                    row[name + "_error"] = str(exc)
        rows.append(row)
    c = sum(r["chronicle"] for r in rows)
    b = sum(r["baseline"] for r in rows)
    return {"asks": len(rows), "chronicle": c, "baseline": b,
            "ungolded": [a.id for a in asks if not a.expect], "rows": rows,
            "pass": c > b}


def http_probe(base: str, token: str | None) -> Callable[[Ask], str]:
    def probe(a: Ask) -> str:
        call = a.call or {"path": "/recall", "body": {"query": a.question}}
        req = urllib.request.Request(
            base.rstrip("/") + call["path"], json.dumps(call["body"]).encode(),
            {"Content-Type": "application/json",
             **({"Authorization": f"Bearer {token}"} if token else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode()
    return probe


def cmd_probe(cmd: str) -> Callable[[Ask], str]:
    def probe(a: Ask) -> str:
        return subprocess.run(cmd, shell=True, input=a.question, text=True,
                              capture_output=True, timeout=120, check=True).stdout
    return probe


def main(argv: list[str]) -> int:
    path = argv[1] if len(argv) > 1 else "eval/life.json"
    asks = [Ask(**q) for q in json.load(open(path))]
    base, cmd = os.environ.get("CHRONICLE_URL"), os.environ.get("CHRONICLE_BASELINE_CMD")
    if not base or not cmd:
        print("set CHRONICLE_URL and CHRONICLE_BASELINE_CMD", file=sys.stderr)
        return 2
    res = score(asks, http_probe(base, os.environ.get("CHRONICLE_TOKEN")), cmd_probe(cmd))
    print(f"asks {res['asks']}  chronicle {res['chronicle']}  "
          f"telegram-sync+hindsight {res['baseline']}  "
          f"without gold {len(res['ungolded'])}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
