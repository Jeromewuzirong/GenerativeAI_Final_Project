"""Writing new puzzles with retrieval-augmented generation, then checking them before anyone plays them.

1. Retrieve: embed the player's theme and every mild puzzle in the bank; the most similar ones become the
   prompt's examples (RAG). Without retrieval, the same fixed examples are used every time.
2. Generate: the strong model writes one puzzle with a strict JSON schema.
3. Check (week 8: generation you can verify). The model's puzzle is only kept if it passes every check:
   - form: 2-4 key facts, a short scenario, and no key fact copied into the scenario;
   - safety: the moderation model flags nothing in the text;
   - novelty: it is not a near copy of a puzzle in the bank (embedding similarity below NOVELTY_LIMIT);
   - consistency: our own judge, given the solution as if it were a player's explanation, finds every key fact;
   - answerable: our own host, asked each key fact as a question, answers Yes;
   - not obvious: the cheap model guesses from the scenario alone, before any question, and our judge scores the
     guess; if it already has more than half the key facts, the puzzle has no real twist (prompts/guess_v1.md);
   - review: a second strong-model call grades the puzzle on a rubric (prompts/review_v1.md): the solution explains
     every detail, there is a real twist, it is fair, it is suitable for a classroom.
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

PROMPT_VERSION = "generate_v3"  # v2 added a guiding question ("ask"); v3 plans the wrong assumption first
GEN_MODEL = llm.STRONG_MODEL
GENERATED_PATH = ROOT / "data" / "generated.json"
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
REVIEW_VERSION = "review_v1"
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
           "generate_v3": _schema(["fact", "hint", "ask"], plan_first=True)}
SCHEMA = SCHEMAS[PROMPT_VERSION]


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


def generate(theme: str, use_rag: bool = True, model: str | None = None, prompt_version: str = PROMPT_VERSION) -> dict:
    """One new puzzle (not yet checked), with the ids of the examples it was shown."""
    with_ask = prompt_version != "generate_v1"
    theme = theme.strip()[:MAX_THEME_CHARS] or "everyday life"
    if use_rag:
        examples = [p for p, _ in retrieve(theme)]
    else:
        by_id = {p["id"]: p for p in bank()}
        examples = [by_id[i] for i in FIXED_EXAMPLES]
    template = (PROMPTS_DIR / f"{prompt_version}.md").read_text(encoding="utf-8")
    system = template.replace("<<EXAMPLES>>", "\n\n".join(_format_example(p, with_ask) for p in examples))
    out = llm.structured_call(
        model=model or GEN_MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": f"<theme>{theme}</theme>"}],
        schema_name="new_puzzle",
        schema=SCHEMAS[prompt_version],
        max_tokens=700,
        tag=f"generate:{prompt_version}{'' if use_rag else ':no-rag'}",
    )
    slug = re.sub(r"[^a-z0-9]+", "-", out["title"].lower()).strip("-") or "puzzle"
    return {
        "id": f"ai-{slug}",
        "title": out["title"],
        "difficulty": out["difficulty"],
        "rating": "mild",
        "source": f"AI-generated ({model or GEN_MODEL}, {prompt_version}, {'retrieval' if use_rag else 'fixed examples'})",
        "theme": theme,
        "examples": [p["id"] for p in examples],
        "scenario": out["scenario"],
        "solution": out["solution"],
        **({"misleading_assumption": out["misleading_assumption"]} if "misleading_assumption" in out else {}),
        "key_facts": [{"id": i, "fact": f["fact"], "hint": f["hint"], **({"ask": f["ask"]} if with_ask else {})} for i, f in enumerate(out["key_facts"], 1)],
    }


def _content_words(text: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "is", "was", "were", "are", "her", "his", "he",
            "she", "they", "it", "that", "this", "for", "with", "at", "by", "be", "as", "so", "from", "their", "had"}
    return {w for w in re.findall(r"[a-z']+", text.lower()) if w not in stop}


def review(puzzle: dict, model: str | None = None) -> dict:
    """The rubric review: {criterion: {"reason", "pass"}}."""
    facts = "\n".join(f"{f['id']}. {f['fact']}" for f in puzzle["key_facts"])
    text = f"Title: {puzzle['title']}\nScenario: {puzzle['scenario']}\nSolution: {puzzle['solution']}\nKey facts:\n{facts}"
    return llm.structured_call(
        model=model or GEN_MODEL,
        messages=[
            {"role": "system", "content": (PROMPTS_DIR / f"{REVIEW_VERSION}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": f"<puzzle>{text}</puzzle>"},
        ],
        schema_name="puzzle_review",
        schema=REVIEW_SCHEMA,
        max_tokens=500,
        tag=f"generate:{REVIEW_VERSION}",
    )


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


def check(puzzle: dict, with_review: bool = True, with_guess: bool = True) -> list[dict]:
    """Run every check; each result is {"check", "ok", "detail"}. Cheap checks first; costly ones are skipped
    once something has failed."""
    results: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        results.append({"check": name, "ok": bool(ok), "detail": detail})

    n = len(puzzle["key_facts"])
    words = len(puzzle["scenario"].split())
    copied = [f["id"] for f in puzzle["key_facts"] if len(_content_words(f["fact"])) >= 2
              and _content_words(f["fact"]) <= _content_words(puzzle["scenario"])]
    # a guiding question must be a question and must not simply restate its fact
    bad_asks = [f["id"] for f in puzzle["key_facts"] if "ask" in f and (not f["ask"].strip().endswith("?")
                or _content_words(f["fact"]) <= _content_words(f["ask"]) | _content_words(puzzle["scenario"]))]
    add("form", 2 <= n <= 4 and words <= MAX_SCENARIO_WORDS and not copied and not bad_asks,
        f"{n} key facts, scenario {words} words" + (f", key facts {copied} already in the scenario" if copied else "")
        + (f", guiding questions {bad_asks} give the fact away" if bad_asks else ""))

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

    if with_review and all(r["ok"] for r in results):
        rv = review(puzzle)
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
