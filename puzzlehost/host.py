"""The host: answers a player's question with Yes / No / Irrelevant."""

from __future__ import annotations

import re

from . import llm
from .puzzles import fill_prompt

PROMPT_VERSION = "host_v4"
MAX_QUESTION_CHARS = 300
ANSWERS = ("Yes", "No", "Irrelevant")

# host_v1 and host_v2 use this schema. It stays unchanged so their cached results remain valid.
SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "answer": {"type": "string", "enum": list(ANSWERS)},
        "key_fact": {"type": ["integer", "null"]},
    },
    "required": ["reason", "answer", "key_fact"],
    "additionalProperties": False,
}

# From host_v3 on, the model must quote the words in the question that reveal the fact
# before it may tag one. The quote is checked in code (see `ask`).
SCHEMA_WITH_EVIDENCE = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "answer": {"type": "string", "enum": list(ANSWERS)},
        "evidence": {"type": "string"},
        "key_fact": {"type": ["integer", "null"]},
    },
    "required": ["reason", "answer", "evidence", "key_fact"],
    "additionalProperties": False,
}

SCHEMAS = {"host_v1": SCHEMA, "host_v2": SCHEMA}


def schema_for(prompt_version: str) -> dict:
    return SCHEMAS.get(prompt_version, SCHEMA_WITH_EVIDENCE)


def _normalize(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def evidence_is_quote(evidence: str, question: str) -> bool:
    """True when the evidence is non-empty and appears word for word in the question
    (ignoring case and punctuation)."""
    ev = _normalize(evidence)
    return bool(ev) and f" {ev} " in f" {_normalize(question)} "


def build_messages(puzzle: dict, question: str, prompt_version: str = PROMPT_VERSION) -> list[dict]:
    question = question.strip()[:MAX_QUESTION_CHARS]
    return [
        {"role": "system", "content": fill_prompt(prompt_version, puzzle)},
        {"role": "user", "content": f"<question>{question}</question>"},
    ]


def ask(puzzle: dict, question: str, model: str | None = None, prompt_version: str = PROMPT_VERSION) -> dict:
    """Return {"answer", "key_fact", "reason", ...}. Only "answer" is meant for the player."""
    messages = build_messages(puzzle, question, prompt_version)
    result = llm.structured_call(
        model=model or llm.CHEAP_MODEL,
        messages=messages,
        schema_name="host_answer",
        schema=schema_for(prompt_version),
        max_tokens=120 if prompt_version in SCHEMAS else 160,  # v1/v2 keep 120 so their cache stays valid
        tag=f"host:{prompt_version}",
    )
    valid_ids = {f["id"] for f in puzzle["key_facts"]}
    # A key fact only counts as found on a "Yes" and when the id really exists.
    if result["answer"] != "Yes" or result["key_fact"] not in valid_ids:
        result["key_fact"] = None
    # With an evidence field, the tag also needs a real quote from the player's question.
    if "evidence" in result and not evidence_is_quote(result["evidence"], question.strip()[:MAX_QUESTION_CHARS]):
        result["key_fact"] = None
    return result
