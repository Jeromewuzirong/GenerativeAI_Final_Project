"""Model calls with structured output, a local response cache, token logging and a daily cap.

Every call goes through `structured_call`, so cost controls live in one place:
- identical requests are answered from a local SQLite cache (no API call)
- every real call is logged to logs/usage.csv with its token counts
- once today's logged tokens reach DAILY_TOKEN_CAP, further real calls are refused
  (DAILY_TOKEN_CAP=0 turns the cap off; usage is still logged)
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

CHEAP_MODEL = os.getenv("CHEAP_MODEL", "gpt-4o-mini")
STRONG_MODEL = os.getenv("STRONG_MODEL", "gpt-4o")
EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
MODERATION_MODEL = "omni-moderation-latest"
DAILY_TOKEN_CAP = int(os.getenv("DAILY_TOKEN_CAP", "200000"))

CACHE_PATH = ROOT / ".cache" / "llm_cache.sqlite"
USAGE_PATH = ROOT / "logs" / "usage.csv"
USAGE_FIELDS = ["timestamp", "date", "tag", "model", "prompt_tokens", "cached_prompt_tokens", "completion_tokens"]


class BudgetExceeded(RuntimeError):
    """Raised when today's token use has reached DAILY_TOKEN_CAP."""


_client = None


def get_client():
    """The OpenAI client, created on first use so offline code paths never need a key."""
    global _client
    if _client is None:
        from openai import OpenAI

        _client = OpenAI()
    return _client


def set_client(client) -> None:
    """Swap in another client (used by the offline tests)."""
    global _client
    _client = client


def _db() -> sqlite3.Connection:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(CACHE_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, response TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector TEXT NOT NULL)")
    return con


def tokens_used_today() -> int:
    if not USAGE_PATH.exists():
        return 0
    today = dt.date.today().isoformat()
    total = 0
    with USAGE_PATH.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["date"] == today:
                total += int(row["prompt_tokens"]) + int(row["completion_tokens"])
    return total


def _log_usage(tag: str, model: str, usage) -> None:
    USAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    new_file = not USAGE_PATH.exists()
    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", 0) or 0
    now = dt.datetime.now()
    with USAGE_PATH.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=USAGE_FIELDS)
        if new_file:
            w.writeheader()
        w.writerow({
            "timestamp": now.isoformat(timespec="seconds"),
            "date": now.date().isoformat(),
            "tag": tag,
            "model": model,
            "prompt_tokens": usage.prompt_tokens,
            "cached_prompt_tokens": cached,
            "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
        })


def structured_call(
    *,
    model: str,
    messages: list[dict],
    schema_name: str,
    schema: dict,
    max_tokens: int = 200,
    tag: str = "",
) -> dict:
    """Call the model with a strict JSON schema and return the parsed object."""
    key = hashlib.sha256(
        json.dumps([model, messages, schema_name, schema, max_tokens], sort_keys=True).encode("utf-8")
    ).hexdigest()

    with _db() as con:
        row = con.execute("SELECT response FROM cache WHERE key = ?", (key,)).fetchone()
    if row:
        return json.loads(row[0])

    _check_budget()

    resp = get_client().chat.completions.create(
        model=model,
        messages=messages,
        temperature=0,
        max_completion_tokens=max_tokens,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        },
    )
    content = resp.choices[0].message.content
    _log_usage(tag, model, resp.usage)

    result = json.loads(content)
    with _db() as con:
        con.execute("INSERT OR REPLACE INTO cache (key, response) VALUES (?, ?)", (key, content))
    return result


def _check_budget() -> None:
    if DAILY_TOKEN_CAP > 0 and tokens_used_today() >= DAILY_TOKEN_CAP:
        raise BudgetExceeded(
            f"Today's token use has reached DAILY_TOKEN_CAP ({DAILY_TOKEN_CAP}). Raise it in .env or try tomorrow."
        )


def embed(texts: list[str], model: str | None = None, tag: str = "embed") -> list[list[float]]:
    """Embedding vectors for `texts`, in order. Each text is cached on its own, so only new texts cost tokens."""
    model = model or EMBED_MODEL
    keys = [hashlib.sha256(json.dumps([model, t]).encode("utf-8")).hexdigest() for t in texts]
    found: dict[str, list[float]] = {}
    with _db() as con:
        for k in set(keys):
            row = con.execute("SELECT vector FROM embeddings WHERE key = ?", (k,)).fetchone()
            if row:
                found[k] = json.loads(row[0])
    missing = [(k, t) for k, t in zip(keys, texts) if k not in found]
    missing = list(dict(missing).items())  # one request per distinct text
    if missing:
        _check_budget()
        resp = get_client().embeddings.create(model=model, input=[t for _, t in missing])
        _log_usage(tag, model, resp.usage)
        with _db() as con:
            for (k, _), d in zip(missing, resp.data):
                found[k] = d.embedding
                con.execute("INSERT OR REPLACE INTO embeddings (key, vector) VALUES (?, ?)", (k, json.dumps(d.embedding)))
    return [found[k] for k in keys]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def moderate(text: str) -> list[str]:
    """Categories the moderation model flags in `text` (empty list = nothing flagged). Free, but still cached."""
    key = hashlib.sha256(json.dumps([MODERATION_MODEL, text]).encode("utf-8")).hexdigest()
    with _db() as con:
        row = con.execute("SELECT response FROM cache WHERE key = ?", (key,)).fetchone()
    if row:
        return json.loads(row[0])
    result = get_client().moderations.create(model=MODERATION_MODEL, input=text).results[0]
    cats = result.categories.model_dump() if hasattr(result.categories, "model_dump") else dict(result.categories)
    flagged = sorted(k for k, v in cats.items() if v)
    with _db() as con:
        con.execute("INSERT OR REPLACE INTO cache (key, response) VALUES (?, ?)", (key, json.dumps(flagged)))
    return flagged
