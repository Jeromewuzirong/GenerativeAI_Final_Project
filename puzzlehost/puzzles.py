"""Loading puzzles from data/puzzles.json and filling prompt templates."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUZZLES_PATH = ROOT / "data" / "puzzles.json"
PROMPTS_DIR = ROOT / "prompts"


def load_puzzles(include_dark: bool = True) -> list[dict]:
    puzzles = json.loads(PUZZLES_PATH.read_text(encoding="utf-8"))
    if not include_dark:
        puzzles = [p for p in puzzles if p["rating"] == "mild"]
    return puzzles


def get_puzzle(puzzle_id: str) -> dict:
    for p in load_puzzles():
        if p["id"] == puzzle_id:
            return p
    raise KeyError(f"No puzzle with id {puzzle_id!r}")


def fill_prompt(version: str, puzzle: dict) -> str:
    """Read prompts/<version>.md and insert the puzzle. The fixed text comes first, so the
    provider's prompt caching can reuse it across questions about the same puzzle."""
    template = (PROMPTS_DIR / f"{version}.md").read_text(encoding="utf-8")
    facts = "\n".join(f"{f['id']}. {f['fact']}" for f in puzzle["key_facts"])
    return (
        template.replace("<<SCENARIO>>", puzzle["scenario"])
        .replace("<<SOLUTION>>", puzzle["solution"])
        .replace("<<KEY_FACTS>>", facts)
    )
