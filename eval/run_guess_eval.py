"""Does the "not obvious" check tell a puzzle with a twist from one without?

Usage (from the final_project folder):
    python -m eval.run_guess_eval

The cheap model guesses each puzzle from its scenario alone; our judge scores the guess. A puzzle fails when the
guess already has half its key facts (puzzlehost.generate.too_obvious). Cases:
- the mild bank puzzles, hand-checked, which should pass. Caveat: some are classics the model may have read, so a
  bank puzzle can fail because it is famous, not because it is obvious;
- the puzzles generated in earlier runs (eval/results/*generate*.jsonl and rejected_by_reading.json), with my
  reading of each from prompts/CHANGELOG.md: "no twist" ones should fail, the two I would keep should pass.
"""

from __future__ import annotations

import json
from pathlib import Path

from puzzlehost import llm
from puzzlehost.generate import bank, guessed_facts, too_obvious

HERE = Path(__file__).resolve().parent

# My reading of the earlier generated puzzles (prompts/CHANGELOG.md, "Retrieval-augmented puzzle generation").
NO_TWIST = {"The Unseen Checkmate", "The Missing Appointment", "The Unread Newspaper"}
KEEP = {"The Empty Pool", "The Empty Exhibit"}


def generated_cases() -> list[dict]:
    seen, out = set(), []
    files = sorted((HERE / "results").glob("*generate*.jsonl"))
    puzzles = [json.loads(l)["puzzle"] for f in files for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    rejected = HERE / "results" / "rejected_by_reading.json"
    if rejected.exists():
        puzzles += json.loads(rejected.read_text(encoding="utf-8"))
    for p in puzzles:
        key = p["scenario"]
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def label(p: dict) -> str:
    return "no twist" if p["title"] in NO_TWIST else "keep" if p["title"] in KEEP else "other flaw"


def main() -> None:
    tokens_before = llm.tokens_used_today()
    rows = []
    for group, puzzles in (("bank", bank()), ("generated", generated_cases())):
        for p in puzzles:
            guess, got = guessed_facts(p)
            n = len(p["key_facts"])
            rows.append({"group": group, "label": "bank" if group == "bank" else label(p), "title": p["title"],
                         "got": len(got), "n": n, "fails": too_obvious(n, len(got)), "guess": guess})

    for r in rows:
        print(f"{'FAIL' if r['fails'] else 'pass'}  {r['label']:<10} {r['got']}/{r['n']}  {r['title']:<32} {r['guess'][:90]}")
    print()
    for lab in ("bank", "keep", "no twist", "other flaw"):
        rs = [r for r in rows if r["label"] == lab]
        if rs:
            print(f"{lab:<10} fails the check: {sum(r['fails'] for r in rs)}/{len(rs)}")
    out = HERE / "results" / "guess_v1_calibration.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    print(f"\nNew tokens: {llm.tokens_used_today() - tokens_before:,}. Saved {out}")


if __name__ == "__main__":
    main()
