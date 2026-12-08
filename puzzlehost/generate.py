"""Writing new puzzles with retrieval-augmented generation, then checking them before anyone plays them.

1. Retrieve: embed the player's theme and every mild puzzle in the bank; the most similar ones become the
   prompt's examples (RAG). Without retrieval, the same fixed examples are used every time.
2. Generate: the strong model writes one puzzle with a strict JSON schema.
3. Check (week 8: generation you can verify). The model's puzzle is only kept if it passes every check:
   - form: 2-4 key facts, a short scenario, and no key fact copied into the scenario;
   - overlap: the solution is mostly words the scenario does not use, and no key fact shares more than half its
     words with the scenario;
   - safety: the moderation model flags nothing in the text;
   - novelty: it is not a near copy of a puzzle in the bank (embedding similarity below NOVELTY_LIMIT);
   - consistency: our own judge, given the solution as if it were a player's explanation, finds every key fact;
   - answerable: our own host, asked each key fact as a question, answers Yes;
   - not obvious: the cheap model guesses from the scenario alone, before any question, and our judge scores the
     guess; if it already has more than half the key facts, the puzzle has no real twist (prompts/guess_v1.md);
   - self-check: the creation guide's five-step check (prompts/revise_v1.md); any problem it lists rejects the puzzle;
   - review: a second strong-model call grades the puzzle (prompts/review_v2.md): logic, fun, twist, fairness and
     concision scored 1-5 and weighted, an "of course!" test, and suitability. review_v1 was a pass/fail rubric.
   consistency and answerable reuse the game's judge and host, so a puzzle that passes is one the game can run.
   The first five only show that a puzzle works; the review was added after reading generated puzzles that passed
   all five but were broken ("walking backwards leaves no footprints") or unsuitable (sneaking past security).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import llm
from .host import ask
from .judge import judge
from .puzzles import PROMPTS_DIR, ROOT, load_puzzles

PROMPT_VERSION = "generate_v7"  # v2: guiding question; v3: wrong assumption first; v4: everyday only;
# v5: creation-guide method; v6: the guide copied as it is; v7: v5 with three ideas first and the lessons of v5/v6
FEEDBACK_ROUNDS = 1  # generate_v7: a draft with problems is written again once, with its problems listed
# overlap: a key fact may share at most half of its words with the scenario, and the solution must be mostly new words.
# Every bank puzzle's solution is at least 0.69 new words (median 0.81); one bank fact (two-pairs) shares 0.8 of its words.
FACT_OVERLAP_MAX = 0.5
SOLUTION_NEW_MIN = 0.65
GEN_MODEL = llm.STRONG_MODEL
GENERATED_PATH = ROOT / "data" / "generated.json"
REJECTED_PATH = ROOT / "data" / "rejected.json"  # passed every check but removed after reading; never saved again
MAX_AVOID = 5  # earlier puzzles for the same theme shown to the model so a new try gives a new puzzle
MAX_THEME_CHARS = 80
K_EXAMPLES = 3
FIXED_EXAMPLES = ["silent-concert", "late-bus", "wrong-answer"]  # used when retrieval is off
# The most alike pair of different puzzles in the bank scores 0.646 (two birthday puzzles), the median 0.22.
# A new puzzle above 0.75 is closer to a bank puzzle than any two bank puzzles are to each other.
NOVELTY_LIMIT = 0.75
MAX_SCENARIO_WORDS = 70
GUESS_VERSION = "guess_v1"
GUESS_MODEL = llm.CHEAP_MODEL
GUESS_SCHEMA = {"type": "object", "properties": {"guess": {"type": "string"}}, "required": ["guess"],
                "additionalProperties": False}
REVIEW_VERSION = "review_v2"  # the creation guide's 5-dimension scoring; review_v1 was pass/fail
CRITERIA = ["explains", "twist", "fair", "suitable"]
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        c: {
            "type": "object",
            "properties": {"reason": {"type": "string"}, "pass": {"type": "boolean"}},
            "required": ["reason", "pass"],
            "additionalProperties": False,
        }
        for c in CRITERIA
    },
    "required": CRITERIA,
    "additionalProperties": False,
}

# review_v2: the five weighted dimensions of the turtle-soup creation guide, scored 1-5, plus its quick test
REVIEW2_WEIGHTS = {"logic": 0.30, "fun": 0.25, "twist": 0.20, "fairness": 0.15, "concise": 0.10}
REVIEW2_PASS = 3.0  # the guide's lowest playable rating (3 stars)
_scored = {"type": "object", "properties": {"reason": {"type": "string"}, "score": {"type": "integer", "enum": [1, 2, 3, 4, 5]}},
           "required": ["reason", "score"], "additionalProperties": False}
_judged = {"type": "object", "properties": {"reason": {"type": "string"}, "pass": {"type": "boolean"}},
           "required": ["reason", "pass"], "additionalProperties": False}
REVIEW2_SCHEMA = {
    "type": "object",
    "properties": {**{d: _scored for d in REVIEW2_WEIGHTS}, "aha": _judged, "suitable": _judged},
    "required": [*REVIEW2_WEIGHTS, "aha", "suitable"],
    "additionalProperties": False,
}
REVISE_VERSION = "revise_v1"  # self-check and rewrite (tried; the rewrite kept the problems it had listed)
# The self-check gate. revise_v1's list of problems ("find what to fix") rejected the puzzle on any problem, including
# small suggestions; revise_v2 asked the same steps as pass/fail and passed everything. revise_v3 listed problems
# without rewriting and marked each "must_fix" or "could_improve" (only "must_fix" rejecting); it marked every
# problem "must_fix", one per check, and rejected all 16 test themes, so revise_v1 stays the gate.
SELF_CHECK_VERSION = "revise_v1"
SEVERITIES = ["must_fix", "could_improve"]
SELF_CHECK3_SCHEMA = {
    "type": "object",
    "properties": {"problems": {"type": "array", "items": {
        "type": "object",
        "properties": {"step": {"type": "string", "enum": ["read_aloud", "reason_backwards", "complete", "logic", "play", "rules"]},
                       "problem": {"type": "string"}, "severity": {"type": "string", "enum": SEVERITIES}},
        "required": ["step", "problem", "severity"], "additionalProperties": False}}},
    "required": ["problems"],
    "additionalProperties": False,
}
SELF_CHECK_STEPS = ["read_aloud", "reason_backwards", "complete", "logic", "play", "rules"]
SELF_CHECK_SCHEMA = {
    "type": "object",
    "properties": {**{s: _judged for s in SELF_CHECK_STEPS}, "problems": {"type": "array", "items": {"type": "string"}}},
    "required": [*SELF_CHECK_STEPS, "problems"],
    "additionalProperties": False,
}
MISDIRECTIONS = ["perspective", "time", "identity", "place", "behaviour"]


def _schema_v5() -> dict:
    """generate_v5, after the turtle-soup creation guide: misdirection and the true story first, the scenario cut from
    it, then an explanation for every detail of the scenario."""
    s = {"type": "string"}
    facts = ["fact", "hint", "ask"]
    clue = {"type": "object", "properties": {"detail": s, "explanation": s}, "required": ["detail", "explanation"],
            "additionalProperties": False}
    order = ["misdirection", "misleading_assumption", "background", "events", "motive", "solution", "title",
             "scenario", "clue_explanations", "key_facts", "difficulty"]
    props = {
        "misdirection": {"type": "string", "enum": MISDIRECTIONS},
        "misleading_assumption": s, "background": s, "events": s, "motive": s, "solution": s, "title": s, "scenario": s,
        "clue_explanations": {"type": "array", "items": clue},
        "key_facts": {"type": "array", "items": {"type": "object", "properties": {f: s for f in facts},
                                                 "required": facts, "additionalProperties": False}},
        "difficulty": {"type": "string", "enum": ["easy", "medium"]},
    }
    return {"type": "object", "properties": {k: props[k] for k in order}, "required": order,
            "additionalProperties": False}


def _schema_v7() -> dict:
    """generate_v7: three ideas, each with the first guess a player would make, and a choice; then generate_v5's
    story-first fields."""
    s = {"type": "string"}
    idea = {"type": "object", "properties": {"situation": s, "first_guess": s, "truth": s},
            "required": ["situation", "first_guess", "truth"], "additionalProperties": False}
    v5 = _schema_v5()
    props = {"ideas": {"type": "array", "items": idea}, "chosen": {"type": "integer", "enum": [1, 2, 3]},
             "choice_reason": s, **v5["properties"]}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _schema_v6() -> dict:
    """generate_v6, the creation guide copied as it is: its own order (twist, story, logic check, a first scenario,
    the 5-step quick self-check, the final scenario), then its clue explanations, three hints and key questions."""
    s = {"type": "string"}

    def obj(fields: dict) -> dict:
        return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}

    props = {
        "twist": s, "background": s, "events": s, "motive": s, "logic_check": s, "draft_scenario": s,
        "self_check": obj({k: s for k in ["read_aloud", "reason_backwards", "complete", "logic", "play"]}),
        "scenario": s,
        "clue_explanations": {"type": "array", "items": obj({"detail": s, "explanation": s})},
        "hints": obj({"light": s, "medium": s, "strong": s}),
        "key_questions": {"type": "array", "items": obj({"question": s, "answer": {"type": "string", "enum": ["Yes", "No", "Irrelevant"]}, "purpose": s})},
        "title": s, "solution": s,
        "key_facts": {"type": "array", "items": obj({f: s for f in ["fact", "hint", "ask"]})},
        "difficulty": {"type": "string", "enum": ["easy", "medium"]},
    }
    return obj(props)


def _schema(fact_fields: list[str], plan_first: bool = False) -> dict:
    # plan_first (generate_v3): the model writes the wrong assumption and the hidden fact before the scenario
    plan = ["misleading_assumption"] if plan_first else []
    return {
        "type": "object",
        "properties": {
            **{f: {"type": "string"} for f in plan},
            "title": {"type": "string"},
            "scenario": {"type": "string"},
            "solution": {"type": "string"},
            "key_facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {f: {"type": "string"} for f in fact_fields},
                    "required": fact_fields,
                    "additionalProperties": False,
                },
            },
            "difficulty": {"type": "string", "enum": ["easy", "medium"]},
        },
        "required": [*plan, "title", "scenario", "solution", "key_facts", "difficulty"],
        "additionalProperties": False,
    }


# Old versions keep their schema, so their cached runs can be repeated exactly.
SCHEMAS = {"generate_v1": _schema(["fact", "hint"]), "generate_v2": _schema(["fact", "hint", "ask"]),
           "generate_v3": _schema(["fact", "hint", "ask"], plan_first=True),
           "generate_v4": _schema(["fact", "hint", "ask"], plan_first=True),  # v4: same fields, everyday-only rule
           "generate_v5": _schema_v5(), "generate_v6": _schema_v6(),
           "generate_v7": _schema_v7()}
SCHEMA = SCHEMAS[PROMPT_VERSION]
REVISE_SCHEMA = {"type": "object",
                 "properties": {"problems": {"type": "array", "items": {"type": "string"}}, "puzzle": SCHEMAS["generate_v5"]},
                 "required": ["problems", "puzzle"], "additionalProperties": False}
V5_EXTRA = ["misdirection", "misleading_assumption", "background", "events", "motive", "clue_explanations"]
V6_EXTRA = ["twist", "background", "events", "motive", "logic_check", "draft_scenario", "self_check",
            "clue_explanations", "hints", "key_questions"]
STORY_FIRST = {"generate_v5", "generate_v6", "generate_v7"}  # the creation-guide versions: longer output, revise_v1 gate


def _doc(p: dict) -> str:
    return f"{p['scenario']}\n{p['solution']}"


def bank() -> list[dict]:
    """Puzzles used as examples and for the novelty check: the mild bank puzzles only."""
    return load_puzzles(include_dark=False)


def retrieve(theme: str, k: int = K_EXAMPLES) -> list[tuple[dict, float]]:
    """The k bank puzzles most similar to the theme, with their similarity."""
    puzzles = bank()
    vectors = llm.embed([theme, *[_doc(p) for p in puzzles]], tag="generate:retrieve")
    scored = [(p, llm.cosine(vectors[0], v)) for p, v in zip(puzzles, vectors[1:])]
    return sorted(scored, key=lambda x: -x[1])[:k]


def _format_example(p: dict, with_ask: bool = True) -> str:
    facts = "\n".join(
        f"  - {f['fact']} (hint: {f['hint']}" + (f"; question: {f.get('ask', '')})" if with_ask else ")")
        for f in p["key_facts"]
    )
    return f"Title: {p['title']}\nScenario: {p['scenario']}\nSolution: {p['solution']}\nKey facts:\n{facts}\nDifficulty: {p['difficulty']}"


def generate(theme: str, use_rag: bool = True, model: str | None = None, prompt_version: str = PROMPT_VERSION,
             avoid: list[str] | None = None, rewrite: bool = False, with_revision: bool | None = None,
             feedback_rounds: int | None = None) -> dict:
    """One new puzzle (not yet checked), with the ids of the examples it was shown.

    rewrite (generate_v5 only): run revise_v1, which self-checks and rewrites the draft. Off by default: the rewrite kept
    the problems it listed, so the self-check is now a gate in check() instead.
    with_revision: run revise_v1 and keep its problem list (for the revise_v1 gate); by default only when that gate is on.
    feedback_rounds (generate_v7 by default 1): when a draft fails the form or overlap rules or revise_v1 lists a
    problem, the draft and its problems are sent back and the puzzle is written again.

    avoid: scenarios already written for this theme. Calls are cached and run at temperature 0, so the same theme would
    always give the same puzzle; listing the earlier ones changes the request and asks for a different story. With no
    earlier puzzles the request is exactly what the evaluations used, so their cached runs still repeat."""
    with_ask = prompt_version != "generate_v1"
    theme = theme.strip()[:MAX_THEME_CHARS] or "everyday life"
    template = (PROMPTS_DIR / f"{prompt_version}.md").read_text(encoding="utf-8")
    if "<<EXAMPLES>>" not in template:  # generate_v6 uses the creation guide's own examples only
        examples, use_rag = [], False
    elif use_rag:
        examples = [p for p, _ in retrieve(theme)]
    else:
        by_id = {p["id"]: p for p in bank()}
        examples = [by_id[i] for i in FIXED_EXAMPLES]
    system = template.replace("<<EXAMPLES>>", "\n\n".join(_format_example(p, with_ask) for p in examples))
    if with_revision is None:
        with_revision = SELF_CHECK_VERSION == "revise_v1"
    if feedback_rounds is None:
        feedback_rounds = FEEDBACK_ROUNDS if prompt_version == "generate_v7" else 0
    request = _request(theme, avoid)
    drafts = []
    for round_ in range(feedback_rounds + 1):
        out = llm.structured_call(
            model=model or GEN_MODEL,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": request}],
            schema_name="new_puzzle",
            schema=SCHEMAS[prompt_version],
            max_tokens={"generate_v5": 1400, "generate_v6": 2200, "generate_v7": 2000}.get(prompt_version, 700),
            tag=f"generate:{prompt_version}{'' if use_rag else ':no-rag'}",
        )
        problems = None
        if prompt_version in STORY_FIRST and (rewrite or with_revision or feedback_rounds):
            # code checks first (free); then revise_v1, which lists the draft's problems and writes a corrected
            # puzzle. The list is kept for the self-check gate; the rewrite is used only with rewrite=True
            found = draft_problems(out)
            if found or not (rewrite or with_revision):
                problems = found
            else:
                problems, revised = revise(out, model)
                if rewrite:
                    out = revised
        drafts.append({"scenario": out["scenario"], "problems": problems})
        if round_ == feedback_rounds or not real_problems(problems or []):
            break
        request = _request(theme, avoid) + _feedback(out, problems)
    slug = re.sub(r"[^a-z0-9]+", "-", out["title"].lower()).strip("-") or "puzzle"
    return {
        "id": f"ai-{slug}",
        "title": out["title"],
        "difficulty": out["difficulty"],
        "rating": "mild",
        "source": f"AI-generated ({model or GEN_MODEL}, {prompt_version}, {'guide examples' if not examples else 'retrieval' if use_rag else 'fixed examples'})",
        "theme": theme,
        "examples": [p["id"] for p in examples],
        "scenario": out["scenario"],
        "solution": out["solution"],
        **({k: out[k] for k in V6_EXTRA} if prompt_version == "generate_v6" else
           {k: out[k] for k in V5_EXTRA if k in out} if prompt_version in ("generate_v5", "generate_v7") else
           {"misleading_assumption": out["misleading_assumption"]} if "misleading_assumption" in out else {}),
        **({"revision_problems": problems} if problems is not None else {}),
        **({"drafts": drafts} if len(drafts) > 1 else {}),
        **({k: out[k] for k in ("ideas", "chosen", "choice_reason")} if prompt_version == "generate_v7" else {}),
        "key_facts": [{"id": i, "fact": f["fact"], "hint": f["hint"], **({"ask": f["ask"]} if with_ask else {})} for i, f in enumerate(out["key_facts"], 1)],
    }


def revise(draft: dict, model: str | None = None) -> tuple[list[str], dict]:
    """Run the five-step self-check of prompts/revise_v1.md on a generate_v5 draft: (problems found, corrected puzzle)."""
    out = llm.structured_call(
        model=model or GEN_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / f"{REVISE_VERSION}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<draft>{json.dumps(draft, ensure_ascii=False)}</draft>"},
        ],
        schema_name="revised_puzzle",
        schema=REVISE_SCHEMA,
        max_tokens=1800,
        tag=f"generate:{REVISE_VERSION}",
    )
    return out["problems"], out["puzzle"]


def self_check(puzzle: dict, model: str | None = None) -> dict:
    """The five-step self-check of prompts/revise_v2.md, as a gate: {step: {"reason", "pass"}, "problems": [...]}."""
    fields = ["title", *V5_EXTRA, "scenario", "solution"]
    draft = {k: puzzle[k] for k in fields if k in puzzle}
    draft["key_facts"] = [{"fact": f["fact"], "hint": f["hint"]} for f in puzzle["key_facts"]]
    return llm.structured_call(
        model=model or GEN_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / f"{SELF_CHECK_VERSION}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<draft>{json.dumps(draft, ensure_ascii=False)}</draft>"},
        ],
        schema_name="self_check",
        schema=SELF_CHECK_SCHEMA,
        max_tokens=700,
        tag=f"generate:{SELF_CHECK_VERSION}",
    )


def self_check3(puzzle: dict, model: str | None = None) -> list[dict]:
    """The five-step self-check of prompts/revise_v3.md: [{"step", "problem", "severity"}], no rewrite."""
    fields = ["misdirection", "misleading_assumption", "background", "events", "motive", "solution", "title",
              "scenario", "clue_explanations"]
    draft = {k: puzzle[k] for k in fields if k in puzzle}
    draft["key_facts"] = [{k: f[k] for k in ("fact", "hint", "ask") if k in f} for f in puzzle["key_facts"]]
    out = llm.structured_call(
        model=model or GEN_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / "revise_v3.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<draft>{json.dumps(draft, ensure_ascii=False)}</draft>"},
        ],
        schema_name="self_check_v3",
        schema=SELF_CHECK3_SCHEMA,
        max_tokens=700,
        tag="generate:revise_v3",
    )
    return out["problems"]


def real_problems(problems: list[str]) -> list[str]:
    """revise_v1 writes "None" when it finds nothing; drop that and empty lines."""
    return [x for x in problems if x.strip().strip(".").lower() not in {"", "none", "no problems", "no problem"}]


def _feedback(draft: dict, problems: list[str]) -> str:
    listed = "\n".join(f"- {x}" for x in real_problems(problems))
    return ("\n\nYour previous draft for this theme had the problems below. Write the puzzle again so that none of them"
            " remains; change the idea if fixing it is not possible.\n"
            f"<previous_draft>\n{draft['scenario']}\n{draft['solution']}\n</previous_draft>\n<problems>\n{listed}\n</problems>")


def form_result(puzzle: dict) -> tuple[bool, str]:
    """2-4 key facts, a short scenario, no key fact copied into the scenario, guiding questions that are questions and do
    not restate their fact."""
    n = len(puzzle["key_facts"])
    words = len(puzzle["scenario"].split())
    copied = [i for i, f in enumerate(puzzle["key_facts"], 1) if len(_content_words(f["fact"])) >= 2
              and _content_words(f["fact"]) <= _content_words(puzzle["scenario"])]
    bad_asks = [i for i, f in enumerate(puzzle["key_facts"], 1) if "ask" in f and (not f["ask"].strip().endswith("?")
                or _content_words(f["fact"]) <= _content_words(f["ask"]) | _content_words(puzzle["scenario"]))]
    ok = 2 <= n <= 4 and words <= MAX_SCENARIO_WORDS and not copied and not bad_asks
    return ok, (f"{n} key facts, scenario {words} words" + (f", key facts {copied} already in the scenario" if copied else "")
                + (f", guiding questions {bad_asks} give the fact away" if bad_asks else ""))


def overlap(puzzle: dict) -> tuple[list[tuple[int, float]], float]:
    """(share of each key fact's words that are in the scenario, share of the solution's words that are not)."""
    scen = _content_words(puzzle["scenario"])
    facts = [(i, len(_content_words(f["fact"]) & scen) / max(1, len(_content_words(f["fact"]))))
             for i, f in enumerate(puzzle["key_facts"], 1)]
    sol = _content_words(puzzle["solution"])
    return facts, len(sol - scen) / max(1, len(sol))


def overlap_result(puzzle: dict) -> tuple[bool, str]:
    facts, new = overlap(puzzle)
    high = [i for i, o in facts if o > FACT_OVERLAP_MAX]
    ok = not high and new >= SOLUTION_NEW_MIN
    detail = f"solution {new:.0%} new words (at least {SOLUTION_NEW_MIN:.0%})"
    if high:
        detail += f", key facts {high} share more than half their words with the scenario"
    return ok, detail


def draft_problems(out: dict) -> list[str]:
    """The free code checks on a raw draft, as problems the model can fix."""
    p = {**out, "key_facts": [dict(f) for f in out["key_facts"]]}
    found = []
    ok, detail = form_result(p)
    if not ok:
        found.append("form: " + detail + ". A guiding question must not contain its fact's words; no key fact may be"
                     " stated in the scenario.")
    ok, detail = overlap_result(p)
    if not ok:
        found.append("overlap: " + detail + ". The solution must reveal what the scenario hides, not repeat it.")
    return found


def _request(theme: str, avoid: list[str] | None) -> str:
    text = f"<theme>{theme}</theme>"
    if avoid:
        earlier = "\n".join(f"- {s}" for s in avoid[-MAX_AVOID:])
        text += ("\n\nPuzzles already written for this theme. Write a different story, not a variant of these:\n"
                 f"<already_written>\n{earlier}\n</already_written>")
    return text


def _content_words(text: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "is", "was", "were", "are", "her", "his", "he",
            "she", "they", "it", "that", "this", "for", "with", "at", "by", "be", "as", "so", "from", "their", "had"}
    return {w for w in re.findall(r"[a-z']+", text.lower()) if w not in stop}


def review(puzzle: dict, model: str | None = None, review_version: str = REVIEW_VERSION) -> dict:
    """The rubric review. review_v1: {criterion: {"reason", "pass"}}; review_v2: {dimension: {"reason", "score"},
    "aha", "suitable"}."""
    facts = "\n".join(f"{f['id']}. {f['fact']}" for f in puzzle["key_facts"])
    text = f"Title: {puzzle['title']}\nScenario: {puzzle['scenario']}\nSolution: {puzzle['solution']}\nKey facts:\n{facts}"
    v2 = review_version == "review_v2"
    return llm.structured_call(
        model=model or GEN_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / f"{review_version}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<puzzle>{text}</puzzle>"},
        ],
        schema_name="puzzle_review",
        schema=REVIEW2_SCHEMA if v2 else REVIEW_SCHEMA,
        max_tokens=700 if v2 else 500,
        tag=f"generate:{review_version}",
    )


def review2_result(rv: dict) -> tuple[bool, str]:
    """Pass when the weighted score reaches 3 stars, logic is at least 3, the answer is an "aha" and it is suitable."""
    total = sum(w * rv[d]["score"] for d, w in REVIEW2_WEIGHTS.items())
    ok = total >= REVIEW2_PASS and rv["logic"]["score"] >= 3 and rv["aha"]["pass"] and rv["suitable"]["pass"]
    scores = ", ".join(f"{d} {rv[d]['score']}" for d in REVIEW2_WEIGHTS)
    detail = f"score {total:.2f}/5 ({scores}); {'aha' if rv['aha']['pass'] else 'not aha'}"
    if not ok:
        weak = [f"{d}: {rv[d]['reason']}" for d in REVIEW2_WEIGHTS if rv[d]["score"] <= 2]
        weak += [f"{k}: {rv[k]['reason']}" for k in ("aha", "suitable") if not rv[k]["pass"]]
        detail += " | " + "; ".join(weak)
    return ok, detail


def first_guess(puzzle: dict, model: str | None = None) -> str:
    """What a player would guess from the scenario alone, before asking anything (the cheap model)."""
    out = llm.structured_call(
        model=model or GUESS_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / f"{GUESS_VERSION}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<scenario>{puzzle['scenario']}</scenario>"},
        ],
        schema_name="first_guess",
        schema=GUESS_SCHEMA,
        max_tokens=150,
        tag=f"generate:{GUESS_VERSION}",
    )
    return out["guess"]


def guessed_facts(puzzle: dict) -> tuple[str, list[int]]:
    """The first guess and the key facts our judge finds in it."""
    guess = first_guess(puzzle)
    return guess, judge(puzzle, guess)["covered"]


def too_obvious(n_facts: int, n_guessed: int) -> bool:
    """A puzzle is too obvious when a first guess, with no questions, already gets more than half of its key facts.
    "Half or more" was tried first and rejected 6 of the 19 hand-checked bank puzzles, mostly 2-fact ones where one
    lucky fact was enough (prompts/CHANGELOG.md)."""
    return 2 * n_guessed > n_facts


def check(puzzle: dict, with_review: bool = True, with_guess: bool = True,
          review_version: str = REVIEW_VERSION, with_self_check: bool = True,
          self_check_version: str | None = None, with_overlap: bool = True) -> list[dict]:
    """Run every check; each result is {"check", "ok", "detail"}. Cheap checks first; costly ones are skipped
    once something has failed."""
    results: list[dict] = []
    self_check_version = self_check_version or SELF_CHECK_VERSION

    def add(name: str, ok: bool, detail: str) -> None:
        results.append({"check": name, "ok": bool(ok), "detail": detail})

    n = len(puzzle["key_facts"])
    add("form", *form_result(puzzle))
    if with_overlap:
        add("overlap", *overlap_result(puzzle))

    text = "\n".join([puzzle["title"], puzzle["scenario"], puzzle["solution"],
                      *[f["fact"] + " " + f["hint"] for f in puzzle["key_facts"]]])
    flagged = llm.moderate(text)
    add("safety", not flagged, "nothing flagged" if not flagged else "flagged: " + ", ".join(flagged))

    others = bank()
    vectors = llm.embed([_doc(puzzle), *[_doc(p) for p in others]], tag="generate:novelty")
    sim, closest = max((llm.cosine(vectors[0], v), p["id"]) for p, v in zip(others, vectors[1:]))
    add("novelty", sim < NOVELTY_LIMIT, f"closest bank puzzle {closest} at {sim:.2f} (limit {NOVELTY_LIMIT})")

    if not all(r["ok"] for r in results):
        return results

    verdict = judge(puzzle, puzzle["solution"])
    missing = sorted(set(range(1, n + 1)) - set(verdict["covered"]))
    add("consistency", not missing, "the solution states every key fact" if not missing
        else f"the judge does not find key facts {missing} in the solution")

    wrong = []
    for f in puzzle["key_facts"]:
        q = f["fact"].rstrip(".")
        res = ask(puzzle, f"Is it true that {q[0].lower() + q[1:]}?")
        if res["answer"] != "Yes":
            wrong.append(f"{f['id']}: {res['answer']}")
    add("answerable", not wrong, "the host answers Yes to every key fact" if not wrong
        else "the host does not confirm " + "; ".join(wrong))

    if with_guess and all(r["ok"] for r in results):
        guess, got = guessed_facts(puzzle)
        add("not obvious", not too_obvious(n, len(got)),
            f"a first guess gets {len(got)}/{n} key facts" + (f" ({got})" if got else "") + f": “{guess}”")

    if with_self_check and all(r["ok"] for r in results):
        if self_check_version == "revise_v1" and "revision_problems" in puzzle:
            found = real_problems(puzzle["revision_problems"])
            add("self-check", not found, "no problem found" if not found else "; ".join(found))
        elif self_check_version == "revise_v3":
            found = self_check3(puzzle)
            must = [f"{x['step']}: {x['problem']}" for x in found if x["severity"] == "must_fix"]
            could = [f"{x['step']}: {x['problem']}" for x in found if x["severity"] == "could_improve"]
            detail = ("must fix: " + "; ".join(must) if must else "nothing to fix")
            add("self-check", not must, detail + (" | could improve: " + "; ".join(could) if could else ""))
        elif self_check_version == "revise_v2":
            sc = self_check(puzzle)
            failed = [s for s in SELF_CHECK_STEPS if not sc[s]["pass"]]
            add("self-check", not failed, "no problem found" if not failed
                else "; ".join(f"{s}: {sc[s]['reason']}" for s in failed))

    if with_review and all(r["ok"] for r in results):
        rv = review(puzzle, review_version=review_version)
        if review_version == "review_v2":
            add("review", *review2_result(rv))
        else:
            failed = [c for c in CRITERIA if not rv[c]["pass"]]
            add("review", not failed, "passes the rubric" if not failed
                else "; ".join(f"{c}: {rv[c]['reason']}" for c in failed))
    return results


def passed(results: list[dict]) -> bool:
    return all(r["ok"] for r in results) and {r["check"] for r in results} >= {"consistency", "answerable", "not obvious", "review"}


def load_generated() -> list[dict]:
    if not GENERATED_PATH.exists():
        return []
    return json.loads(GENERATED_PATH.read_text(encoding="utf-8"))


def load_rejected() -> list[dict]:
    if not REJECTED_PATH.exists():
        return []
    return json.loads(REJECTED_PATH.read_text(encoding="utf-8"))


def _same_story(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def earlier_scenarios(theme: str) -> list[str]:
    """Scenarios already saved or rejected for this theme (case and spacing ignored)."""
    key = " ".join(theme.strip().lower().split()) or "everyday life"
    return [p["scenario"] for p in load_generated() + load_rejected()
            if " ".join(p.get("theme", "").lower().split()) == key]


def known_status(puzzle: dict) -> str | None:
    """'saved' or 'rejected' if this exact scenario is already in generated.json or rejected.json, else None."""
    if any(_same_story(puzzle["scenario"], p["scenario"]) for p in load_rejected()):
        return "rejected"
    if any(_same_story(puzzle["scenario"], p["scenario"]) for p in load_generated()):
        return "saved"
    return None


def save_generated(puzzle: dict, results: list[dict]) -> dict:
    """Add a puzzle that passed its checks to data/generated.json, with a unique id."""
    items = load_generated()
    ids = {p["id"] for p in load_puzzles()} | {p["id"] for p in items}
    base, i = puzzle["id"], 2
    while puzzle["id"] in ids:
        puzzle["id"], i = f"{base}-{i}", i + 1
    puzzle["checks"] = results
    items.append(puzzle)
    GENERATED_PATH.parent.mkdir(parents=True, exist_ok=True)
    GENERATED_PATH.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return puzzle
