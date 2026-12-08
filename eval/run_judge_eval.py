"""Score the judge against hand-labeled player explanations.

Usage (from the final_project folder):
    python -m eval.run_judge_eval
    python -m eval.run_judge_eval --prompt judge_v4 --model gpt-4o-mini --note "..."

Each explanation is labeled with the key facts it covers. Two scores:
- explanation accuracy: the judge's covered set matches the label exactly
- per-fact agreement: every (explanation, fact) decision counted separately
Errors are split into false credit (fact marked covered but not stated) and missed credit.
From judge_v5 on the judge also marks facts the explanation contradicts (shown to the player, no penalty), so:
- score accuracy: the judge's score (number of facts stated) matches the labeled score
- penalties: false penalty (marked contradicted but not labeled so) and missed penalty
judge_v1-v4 never mark a contradiction; their score is simply the number of facts covered.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from puzzlehost import llm
from puzzlehost.judge import JUDGE_MODEL, PROMPT_VERSION, judge, score
from puzzlehost.puzzles import get_puzzle

from .run_host_eval import append_experiment, load_cases, next_run

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=JUDGE_MODEL)
    ap.add_argument("--prompt", default=PROMPT_VERSION, help="prompt file name in prompts/, without .md")
    ap.add_argument("--cases", default=str(HERE / "judge_cases.jsonl"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--note", default="")
    args = ap.parse_args()

    cases = load_cases(Path(args.cases), args.limit)
    tokens_before = llm.tokens_used_today()
    rows, errors, by_cat = [], Counter(), {}
    decisions = agreed = score_ok = 0
    stopped = ""
    for c in cases:
        puzzle = get_puzzle(c["puzzle_id"])
        try:
            res = judge(puzzle, c["explanation"], model=args.model, prompt_version=args.prompt)
        except llm.BudgetExceeded as e:
            stopped = f"stopped early after {len(rows)} of {len(cases)} cases: {e}"
            print(f"\n{stopped}")
            break
        expected, got = set(c["expected_covered"]), set(res["covered"])
        exp_con, got_con = set(c.get("expected_contradicted", [])), set(res["contradicted"])
        exact = expected == got
        exp_score = score(sorted(expected), sorted(exp_con))
        score_ok += res["score"] == exp_score
        for f in puzzle["key_facts"]:
            decisions += 1
            if (f["id"] in expected) == (f["id"] in got):
                agreed += 1
        false_credit, missed = sorted(got - expected), sorted(expected - got)
        errors["false credit"] += len(false_credit)
        errors["missed credit"] += len(missed)
        errors["false penalty"] += len(got_con - exp_con)
        errors["missed penalty"] += len(exp_con - got_con)
        by_cat.setdefault(c["category"], []).append(exact)
        rows.append({**c, "got_covered": sorted(got), "got_contradicted": sorted(got_con), "exact": exact,
                     "expected_score": exp_score, "got_score": res["score"], "details": res["details"]})
        note = ""
        if false_credit:
            note += f"  false credit {false_credit}"
        if missed:
            note += f"  missed {missed}"
        if got_con != exp_con:
            note += f"  contradicted: expected {sorted(exp_con)} got {sorted(got_con)}"
        if res["score"] != exp_score:
            note += f"  SCORE {res['score']} (expected {exp_score})"
        print(f"{'OK  ' if exact and got_con == exp_con else 'MISS'} [{c['category']:<13}] expected {sorted(expected)} got {sorted(got)}{note}  | {c['explanation'][:70]}")

    exact_n = sum(r["exact"] for r in rows)
    accuracy = exact_n / len(rows) if rows else 0.0
    fact_accuracy = agreed / decisions if decisions else 0.0
    score_accuracy = score_ok / len(rows) if rows else 0.0
    tokens = llm.tokens_used_today() - tokens_before

    print(f"\nExplanation accuracy (exact match): {exact_n}/{len(rows)} = {accuracy:.1%}   (new tokens this run: {tokens:,})")
    print(f"Per-fact agreement: {agreed}/{decisions} = {fact_accuracy:.1%}   errors: false credit {errors['false credit']}, missed credit {errors['missed credit']}")
    print(f"Score accuracy: {score_ok}/{len(rows)} = {score_accuracy:.1%}   penalties: false {errors['false penalty']}, missed {errors['missed penalty']}")
    print("\nExplanation accuracy by category:")
    for cat, oks in sorted(by_cat.items(), key=lambda kv: sum(kv[1]) / len(kv[1])):
        print(f"  {cat:<14} {sum(oks):>2}/{len(oks):<2} = {sum(oks) / len(oks):.0%}")

    run = next_run()
    out = HERE / "results" / f"run{run:02d}_{args.prompt}_{args.model}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    append_experiment({
        "run": run,
        "eval": "judge",
        "case_set": Path(args.cases).stem,
        "prompt": args.prompt,
        "model": args.model,
        "cases": len(rows),
        "accuracy": f"{accuracy:.3f}",
        "fact_accuracy": f"{fact_accuracy:.3f}",
        "score_accuracy": f"{score_accuracy:.3f}",
        "new_tokens": tokens,
        "note": " | ".join(x for x in (args.note, stopped) if x),
        "results_file": out.name,
    })
    print(f"\nSaved {out} and appended to experiments.csv")


if __name__ == "__main__":
    main()
