"""The judge: checks a player's explanation against the key facts, one by one."""

from __future__ import annotations

from . import llm
from .puzzles import fill_prompt

PROMPT_VERSION = "judge_v5"  # three statuses; v3, v4 and v6 were tried and scored lower (prompts/CHANGELOG.md)
MAX_EXPLANATION_CHARS = 1500
# The judge runs once per game, so it gets the strong model; the host (every question) stays on the cheap one.
# On 43 explanations: judge_v2 on gpt-4o-mini 41/43, on gpt-4o 42/43 with no false credit (prompts/CHANGELOG.md).
JUDGE_MODEL = llm.STRONG_MODEL
MIN_CLAIM_WORDS = 3  # judge_v3 on: "deaf" or "hands waving" is a fragment, not a claim

# judge_v1/v2: the model sets "covered" before writing its reason.
SCHEMA = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "covered": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "covered", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["facts"],
    "additionalProperties": False,
}

# judge_v3 onward: the model first restates the player's claim about the fact, then compares, then decides.
# Strict structured output keeps the property order, so "covered" is generated last.
SCHEMA_WITH_CLAIM = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "claim": {"type": "string"},
                    "reason": {"type": "string"},
                    "covered": {"type": "boolean"},
                },
                "required": ["id", "claim", "reason", "covered"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["facts"],
    "additionalProperties": False,
}

# judge_v5 onward: three statuses per fact. The score counts facts stated; contradicted ones are only shown.
SCHEMA_WITH_STATUS = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "claim": {"type": "string"},
                    "reason": {"type": "string"},
                    "status": {"type": "string", "enum": ["stated", "absent", "contradicted"]},
                },
                "required": ["id", "claim", "reason", "status"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["facts"],
    "additionalProperties": False,
}

SCHEMAS = {"judge_v1": SCHEMA, "judge_v2": SCHEMA, "judge_v3": SCHEMA_WITH_CLAIM, "judge_v4": SCHEMA_WITH_CLAIM}


def schema_for(prompt_version: str) -> dict:
    return SCHEMAS.get(prompt_version, SCHEMA_WITH_STATUS)


def score(covered: list[int], contradicted: list[int]) -> int:
    """One point per fact stated. Contradicted facts are shown to the player but cost nothing.

    (For one day the rule was "-1 per fact contradicted, never below 0"; see prompts/CHANGELOG.md.)
    """
    return len(covered)


def judge(puzzle: dict, explanation: str, model: str | None = None, prompt_version: str = PROMPT_VERSION) -> dict:
    """Return {"covered": [ids], "contradicted": [ids], "score": n, "total": n, "details": [...]}.

    judge_v1-v4 only decide covered / not covered, so "contradicted" is always empty for them.
    """
    explanation = explanation.strip()[:MAX_EXPLANATION_CHARS]
    result = llm.structured_call(
        model=model or JUDGE_MODEL,
        messages=[
            {"role": "system", "content": fill_prompt(prompt_version, puzzle)},
            {"role": "user", "content": f"<explanation>{explanation}</explanation>"},
        ],
        schema_name="judge_result",
        schema=schema_for(prompt_version),
        # v1/v2 keep their original cap so their cached responses stay valid; the claim field needs more room
        max_tokens=60 + (60 if prompt_version in ("judge_v1", "judge_v2") else 100) * len(puzzle["key_facts"]),
        tag=f"judge:{prompt_version}",
    )
    valid_ids = [f["id"] for f in puzzle["key_facts"]]
    facts = [f for f in result["facts"] if f["id"] in valid_ids]
    contradicted: list[int] = []
    if prompt_version in ("judge_v1", "judge_v2"):
        covered = sorted({f["id"] for f in facts if f["covered"]})
    elif prompt_version in SCHEMAS:  # judge_v3, judge_v4
        # code check: a fact can only be covered by a claim the model wrote down,
        # and a one- or two-word fragment from a keyword list is not a claim
        covered = sorted({f["id"] for f in facts if f["covered"] and len(f["claim"].split()) >= MIN_CLAIM_WORDS})
    else:  # judge_v5 on
        # code check: both a point and a penalty need a claim the model wrote down
        covered = sorted({f["id"] for f in facts if f["status"] == "stated" and f["claim"].strip()})
        contradicted = sorted({f["id"] for f in facts if f["status"] == "contradicted" and f["claim"].strip()} - set(covered))
    return {
        "covered": covered,
        "contradicted": contradicted,
        "score": score(covered, contradicted),
        "total": len(valid_ids),
        "details": result["facts"],
    }
