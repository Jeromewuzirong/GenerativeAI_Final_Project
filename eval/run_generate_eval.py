"""Compare puzzle generation with retrieved examples (RAG) and with fixed examples.

Usage (from the final_project folder):
    python -m eval.run_generate_eval --note "..."

For each theme, one puzzle is generated each way and run through every check in puzzlehost.generate. Reported:
- pass rate of each check and overall;
- theme fit: embedding similarity between the theme and the new puzzle;
- closest bank puzzle: highest similarity to any bank puzzle (lower = more original).
Every puzzle and its check results are saved to eval/results/ so they can be read by a person: the checks say
whether a puzzle works, not whether it is fun.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from puzzlehost import llm
from puzzlehost.generate import PROMPT_VERSION, REVIEW_VERSION, SELF_CHECK_VERSION, bank, check, generate, passed, _doc

from .run_host_eval import append_experiment, next_run

HERE = Path(__file__).resolve().parent
THEMES = ["a library", "an airport", "a wedding", "chess", "a supermarket", "snow", "a painter", "a night train"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--note", default="")
    ap.add_argument("--themes", default=",".join(THEMES), help="comma-separated themes")
    ap.add_argument("--rag-only", action="store_true", help="skip the fixed-examples comparison")
    ap.add_argument("--prompt", default=PROMPT_VERSION, help="generator prompt version")
    ap.add_argument("--review", default=REVIEW_VERSION, help="reviewer prompt version")
    ap.add_argument("--rewrite", action="store_true", help="generate_v5 only: self-check and rewrite (revise_v1)")
    ap.add_argument("--no-self-check", action="store_true", help="skip the self-check gate")
    ap.add_argument("--self-check", default=None, help="self-check gate version: revise_v1 (default), revise_v2 or revise_v3")
    args = ap.parse_args()

    tokens_before = llm.tokens_used_today()
    bank_docs = [_doc(p) for p in bank()]
    rows = []
    themes = [t.strip() for t in args.themes.split(",") if t.strip()]
    modes = (True,) if args.rag_only else (True, False)
    for use_rag in modes:
        mode = "retrieval" if use_rag else "fixed examples"
        for theme in themes:
            p = generate(theme, use_rag=use_rag, prompt_version=args.prompt, rewrite=args.rewrite,
                         with_revision=(args.self_check or SELF_CHECK_VERSION) == "revise_v1" and not args.no_self_check)
            results = check(p, review_version=args.review, with_self_check=not args.no_self_check,
                            self_check_version=args.self_check)
            vecs = llm.embed([theme, _doc(p), *bank_docs], tag="eval:generate")
            fit = llm.cosine(vecs[0], vecs[1])
            closest = max(llm.cosine(vecs[1], v) for v in vecs[2:])
            ok = passed(results)
            rows.append({"mode": mode, "theme": theme, "passed": ok, "theme_fit": round(fit, 3),
                         "closest_bank": round(closest, 3), "checks": results, "puzzle": p})
            fails = [f"{r['check']}: {r['detail']}" for r in results if not r["ok"]]
            print(f"{'PASS' if ok else 'FAIL'} [{mode:<14}] {theme:<13} fit {fit:.2f}  closest {closest:.2f}  "
                  f"{p['title']}" + (f"  <- {'; '.join(fails)}" if fails else ""))

    print(f"\n{'':<15}{'passed':>8}{'form':>7}{'safety':>8}{'novelty':>9}{'consist.':>10}{'answer.':>9}{'obvious':>9}{'self-ch.':>9}{'review':>8}{'fit':>7}{'closest':>9}")
    summary = {}
    for mode in ("retrieval", "fixed examples"):
        rs = [r for r in rows if r["mode"] == mode]
        if not rs:
            continue

        def rate(name: str) -> str:
            got = [c["ok"] for r in rs for c in r["checks"] if c["check"] == name]
            return f"{sum(got)}/{len(got)}" if got else "-"

        fit = sum(r["theme_fit"] for r in rs) / len(rs)
        closest = sum(r["closest_bank"] for r in rs) / len(rs)
        summary[mode] = (sum(r["passed"] for r in rs), len(rs), fit, closest)
        print(f"{mode:<15}{sum(r['passed'] for r in rs):>5}/{len(rs):<2}{rate('form'):>7}{rate('safety'):>8}"
              f"{rate('novelty'):>9}{rate('consistency'):>10}{rate('answerable'):>9}{rate('not obvious'):>9}{rate('self-check'):>9}{rate('review'):>8}{fit:>7.2f}{closest:>9.2f}")

    tokens = llm.tokens_used_today() - tokens_before
    run = next_run()
    parts = [args.prompt] + (["rewrite"] if args.rewrite else []) + ([] if args.no_self_check else [f"self-check {args.self_check or SELF_CHECK_VERSION}"])         + ([] if args.review == "review_v1" else [args.review])
    label = " + ".join(parts)
    out = HERE / "results" / (f"run{run:02d}_" + "_".join(p.replace("-", "").replace(" ", "-") for p in parts) + ".jsonl")
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    for mode, (ok, n, fit, closest) in summary.items():
        append_experiment({
            "run": run, "eval": "generate", "case_set": f"{len(themes)} themes, {mode}",
            "prompt": label, "model": "gpt-4o (+ judge, host)", "cases": n,
            "accuracy": f"{ok / n:.3f}", "fact_accuracy": "", "score_accuracy": "",
            "new_tokens": tokens if mode == "retrieval" else 0,
            "note": f"{args.note} | pass rate; theme fit {fit:.2f}, closest bank {closest:.2f}".strip(" |"),
            "results_file": out.name,
        })
    print(f"\nNew tokens this run: {tokens:,}. Saved {out} and appended to experiments.csv")


if __name__ == "__main__":
    main()
