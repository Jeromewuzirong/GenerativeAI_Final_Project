"""Spotting a question the player has (almost) asked before, with embeddings.

Measured on eval/duplicate_pairs.jsonl (prompts/CHANGELOG.md): embeddings score "Is the driver of the *first*
bus her husband?" and "...the *second* bus..." as more alike (0.973) than real paraphrases, so cosine similarity
alone cannot tell a repeat from a different question. Two guards keep false alarms down:
- a high threshold, so only near copies and very close rewordings count;
- a word check: if the two questions differ in a negation, a number or an ordinal word, they are not the same.
Questions with exactly the same words (ignoring case and punctuation) always count: short texts are noisy, and
"Did someone die?" vs "Did someone die??" scored only 0.936.
The app never blocks the question: it shows the earlier one and lets the player ask anyway.
"""

from __future__ import annotations

import re

from . import llm

THRESHOLD = 0.95

# Words whose change flips the meaning while barely moving the embedding.
NEGATIONS = {"not", "no", "never", "nobody", "nothing", "none", "neither", "nor", "n't", "without"}
ORDINALS = {"first", "second", "third", "fourth", "fifth", "last", "next", "previous", "other", "same", "only"}
NUMBERS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "once", "twice"}
SENSITIVE = NEGATIONS | ORDINALS | NUMBERS


def _words(text: str) -> set[str]:
    text = text.lower().replace("n't", " n't")
    return set(re.findall(r"n't|[a-z]+|\d+", text))


def meaning_words_differ(a: str, b: str) -> bool:
    """True when one question has a negation, number or ordinal that the other lacks."""
    wa, wb = _words(a), _words(b)
    diff = wa ^ wb
    return any(w in SENSITIVE or w.isdigit() for w in diff)


def same_words(a: str, b: str) -> bool:
    return re.findall(r"n't|[a-z]+|\d+", a.lower()) == re.findall(r"n't|[a-z]+|\d+", b.lower())


def is_repeat(a: str, b: str, sim: float, threshold: float = THRESHOLD, word_check: bool = True) -> bool:
    if word_check and same_words(a, b):
        return True
    return sim >= threshold and not (word_check and meaning_words_differ(a, b))


def find_repeat(question: str, earlier: list[str], threshold: float = THRESHOLD) -> tuple[int, float] | None:
    """Index and similarity of the earlier question this one repeats, or None."""
    if not earlier:
        return None
    for i, q in enumerate(earlier):  # an exact repeat needs no API call
        if same_words(question, q):
            return (i, 1.0)
    vectors = llm.embed([question, *earlier], tag="similar")
    best = None
    for i, (q, v) in enumerate(zip(earlier, vectors[1:])):
        sim = llm.cosine(vectors[0], v)
        if is_repeat(question, q, sim, threshold) and (best is None or sim > best[1]):
            best = (i, sim)
    return best
