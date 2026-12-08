"""How well embeddings spot a repeated question, at several thresholds, with and without the word check.

Usage (from the final_project folder):
    python -m eval.run_duplicate_eval
    python -m eval.run_duplicate_eval --cases eval/duplicate_pairs_heldout.jsonl

A false alarm (two different questions called a repeat) is worse than a miss: the app would show the player an
earlier answer that does not apply. So precision matters more than recall.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from puzzlehost import llm
from puzzlehost.similar import THRESHOLD, is_repeat

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=str(HERE / "duplicate_pairs.jsonl"))
    args = ap.parse_args()

    pairs = [json.loads(line) for line in Path(args.cases).read_text(encoding="utf-8").splitlines() if line.strip()]
    texts = sorted({p[k] for p in pairs for k in ("a", "b")})
    vec = dict(zip(texts, llm.embed(texts, tag="eval:duplicate")))
    for p in pairs:
        p["sim"] = llm.cosine(vec[p["a"]], vec[p["b"]])

    n_same = sum(p["same"] for p in pairs)
    print(f"{len(pairs)} pairs: {n_same} same question, {len(pairs) - n_same} different\n")
    print(f"{'threshold':>9}  {'word check':>10}  {'caught':>7}  {'false alarms':>12}")
    for t in (0.80, 0.85, 0.90, 0.93, 0.95, 0.97):
        for wc in (False, True):
            hits = [p for p in pairs if is_repeat(p["a"], p["b"], p["sim"], t, wc)]
            caught = sum(p["same"] for p in hits)
            false = [p for p in hits if not p["same"]]
            mark = "  <- default" if t == THRESHOLD and wc else ""
            print(f"{t:>9.2f}  {'on' if wc else 'off':>10}  {caught:>3}/{n_same:<3}  {len(false):>12}{mark}")

    print("\nAt the default (threshold + word check):")
    for p in sorted(pairs, key=lambda p: -p["sim"]):
        got = is_repeat(p["a"], p["b"], p["sim"])
        if got or p["sim"] >= 0.9:
            verdict = "ok   " if got == p["same"] else ("FALSE" if got else "miss ")
            print(f"  {verdict} {p['sim']:.3f} {'same' if p['same'] else 'diff'}  {p['a']} | {p['b']}")


if __name__ == "__main__":
    main()
