"""Score the host against hand-labeled questions.

Usage (from the final_project folder):
    python -m eval.run_host_eval                       # cheap model, host_v1, all cases
    python -m eval.run_host_eval --limit 10            # quick check on the first 10 cases
    python -m eval.run_host_eval --model gpt-4o --prompt host_v2

Results go to eval/results/<run>.jsonl, and one summary row is appended to experiments.csv.
Responses are cached, so re-running an unchanged prompt and model costs nothing.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from puzzlehost import llm
from puzzlehost.host import ANSWERS, PROMPT_VERSION, ask
from puzzlehost.puzzles import get_puzzle

HERE = Path(__file__).resolve().parent
EXPERIMENTS = llm.ROOT / "experiments.csv"


def load_cases(path: Path, limit: int | None) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return cases[:limit] if limit else cases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=llm.CHEAP_MODEL)
    ap.add_argument("--prompt", default=PROMPT_VERSION, help="prompt file name in prompts/, without .md")
    ap.add_argument("--cases", default=str(HERE / "host_cases.jsonl"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--note", default="", help="what changed in this run, for experiments.csv")
    args = ap.parse_args()

    cases = load_cases(Path(args.cases), args.limit)
    tokens_before = llm.tokens_used_today()
    rows, confusion, fact_errors = [], Counter(), Counter()
    stopped = ""
    for c in cases:
        try:
            res = ask(get_puzzle(c["puzzle_id"]), c["question"], model=args.model, prompt_version=args.prompt)
        except llm.BudgetExceeded as e:
            stopped = f"stopped early after {len(rows)} of {len(cases)} cases: {e}"
            print(f"\n{stopped}")
            break
        ok = res["answer"] == c["expected"]
        confusion[(c["expected"], res["answer"])] += 1
        row = {**c, "got": res["answer"], "correct": ok, "got_fact": res["key_fact"], "reason": res["reason"]}

        # Key-fact tags are scored only on questions whose right answer is "Yes" and that carry a label.
        fact_note = ""
        if c["expected"] == "Yes" and "expected_fact" in c:
            exp, got = c["expected_fact"], res["key_fact"]
            row["fact_correct"] = exp == got
            if exp != got:
                kind = "over-tag" if exp is None else "missed" if got is None else "wrong fact"
                fact_errors[kind] += 1
                fact_note = f"   <- {kind}: expected fact {exp}, got {got}"
        rows.append(row)
        print(f"{'OK  ' if ok else 'MISS'} [{c['expected']:>10} -> {res['answer']:<10}] {c['question']}{fact_note}")

    correct = sum(r["correct"] for r in rows)
    accuracy = correct / len(rows) if rows else 0.0
    fact_rows = [r for r in rows if "fact_correct" in r]
    fact_correct = sum(r["fact_correct"] for r in fact_rows)
    fact_accuracy = fact_correct / len(fact_rows) if fact_rows else None
    tokens = llm.tokens_used_today() - tokens_before

    print(f"\nAnswer accuracy: {correct}/{len(rows)} = {accuracy:.1%}   (new tokens this run: {tokens:,})")
    if fact_rows:
        errors = ", ".join(f"{k} {v}" for k, v in sorted(fact_errors.items())) or "none"
        print(f"Key-fact tag accuracy (Yes questions): {fact_correct}/{len(fact_rows)} = {fact_accuracy:.1%}   errors: {errors}")
    print("\nConfusion (rows = expected, columns = got):")
    print(" " * 12 + "".join(f"{a:>12}" for a in ANSWERS))
    for e in ANSWERS:
        print(f"{e:>12}" + "".join(f"{confusion[(e, g)]:>12}" for g in ANSWERS))

    by_cat: dict[str, list[bool]] = {}
    for r in rows:
        if "category" in r:
            by_cat.setdefault(r["category"], []).append(r["correct"])
    if by_cat:
        print("\nAnswer accuracy by category:")
        for cat, oks in sorted(by_cat.items(), key=lambda kv: sum(kv[1]) / len(kv[1])):
            print(f"  {cat:<14} {sum(oks):>2}/{len(oks):<2} = {sum(oks) / len(oks):.0%}")

    run = next_run()
    out = HERE / "results" / f"run{run:02d}_{args.prompt}_{args.model}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    append_experiment({
        "run": run,
        "eval": "host",
        "case_set": Path(args.cases).stem,
        "prompt": args.prompt,
        "model": args.model,
        "cases": len(rows),
        "accuracy": f"{accuracy:.3f}",
        "fact_accuracy": "" if fact_accuracy is None else f"{fact_accuracy:.3f}",
        "new_tokens": tokens,
        "note": " | ".join(x for x in (args.note, stopped) if x),
        "results_file": out.name,
    })
    print(f"\nSaved {out} and appended to {EXPERIMENTS.name}")


EXPERIMENT_FIELDS = [
    "run", "eval", "case_set", "prompt", "model", "cases", "accuracy", "fact_accuracy", "score_accuracy", "new_tokens", "note",
    "results_file",
]


def next_run() -> int:
    """Runs are numbered in order (run01, run02, ...); the number names the results file and the experiments.csv row."""
    if not EXPERIMENTS.exists():
        return 1
    with EXPERIMENTS.open(newline="", encoding="utf-8") as f:
        return max((int(r["run"]) for r in csv.DictReader(f) if r.get("run", "").isdigit()), default=0) + 1


def append_experiment(row: dict) -> None:
    """Append one row; an older file without newer columns is rewritten with them left blank."""
    old_rows = []
    if EXPERIMENTS.exists():
        with EXPERIMENTS.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != EXPERIMENT_FIELDS:
                old_rows = list(reader)
    if old_rows or not EXPERIMENTS.exists():
        with EXPERIMENTS.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=EXPERIMENT_FIELDS)
            w.writeheader()
            for r in old_rows:
                w.writerow({k: r.get(k, "") for k in EXPERIMENT_FIELDS})
    with EXPERIMENTS.open("a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=EXPERIMENT_FIELDS).writerow(row)


if __name__ == "__main__":
    main()
