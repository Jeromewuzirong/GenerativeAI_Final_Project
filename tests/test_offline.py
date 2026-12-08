"""Offline checks: no API key needed, no network calls.

Run:  python -m pytest tests -q     (or: python tests/test_offline.py)
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from puzzlehost import llm  # noqa: E402
from puzzlehost.fake import FakeClient  # noqa: E402
from puzzlehost.host import ask, build_messages  # noqa: E402
from puzzlehost.judge import judge  # noqa: E402
from puzzlehost.puzzles import get_puzzle, load_puzzles  # noqa: E402


def _isolate(tmp: Path) -> None:
    llm.CACHE_PATH = tmp / "cache.sqlite"
    llm.USAGE_PATH = tmp / "usage.csv"


def test_puzzle_bank_is_well_formed():
    puzzles = load_puzzles()
    assert len({p["id"] for p in puzzles}) == len(puzzles)
    for p in puzzles:
        assert p["rating"] in {"mild", "dark"}
        assert p["difficulty"] in {"easy", "medium", "hard"}
        ids = [f["id"] for f in p["key_facts"]]
        assert ids == list(range(1, len(ids) + 1)), p["id"]
        assert all(f["hint"] for f in p["key_facts"])
        # the guiding question shown after a partial score: a question, and not the fact itself
        for f in p["key_facts"]:
            assert f["ask"].strip().endswith("?"), (p["id"], f["id"])
            assert f["ask"].strip().lower() != f["fact"].strip().lower()
    assert all(p["rating"] == "mild" for p in load_puzzles(include_dark=False))


def test_prompt_puts_puzzle_in_system_and_question_last():
    p = get_puzzle("late-bus")
    msgs = build_messages(p, "  Is the driver her husband?  ")
    assert p["solution"] in msgs[0]["content"] and "<<" not in msgs[0]["content"]
    assert msgs[1]["content"] == "<question>Is the driver her husband?</question>"
    assert len(build_messages(p, "x" * 1000)[1]["content"]) < 400  # long input is cut


def test_cache_and_usage_log(tmp_path):
    _isolate(tmp_path)
    fake = FakeClient(host_answer={"reason": "r", "answer": "Yes", "key_fact": 1})
    llm.set_client(fake)
    p = get_puzzle("late-bus")
    first = ask(p, "Is the driver her husband?")
    second = ask(p, "Is the driver her husband?")
    assert first == second and first["key_fact"] == 1
    assert fake.calls == 1  # second answer came from the cache
    assert llm.tokens_used_today() == 120


def test_key_fact_only_counts_on_yes_and_valid_id(tmp_path):
    _isolate(tmp_path)
    p = get_puzzle("late-bus")
    llm.set_client(FakeClient(host_answer={"reason": "r", "answer": "No", "key_fact": 1}))
    assert ask(p, "q1")["key_fact"] is None
    llm.set_client(FakeClient(host_answer={"reason": "r", "answer": "Yes", "key_fact": 99}))
    assert ask(p, "q2")["key_fact"] is None


def test_daily_cap_blocks_new_calls_but_not_cache(tmp_path):
    _isolate(tmp_path)
    llm.set_client(FakeClient())
    p = get_puzzle("late-bus")
    ask(p, "cached question")
    old_cap = llm.DAILY_TOKEN_CAP
    llm.DAILY_TOKEN_CAP = 1
    try:
        ask(p, "cached question")  # still fine: served from cache
        try:
            ask(p, "new question")
        except llm.BudgetExceeded:
            pass
        else:
            raise AssertionError("expected BudgetExceeded")
        llm.DAILY_TOKEN_CAP = 0  # 0 means no cap
        ask(p, "another new question")
    finally:
        llm.DAILY_TOKEN_CAP = old_cap


def test_evidence_must_be_a_quote_from_the_question():
    from puzzlehost.host import evidence_is_quote

    q = "Is the driver her husband?"
    assert evidence_is_quote("driver her husband", q)
    assert evidence_is_quote("Driver her HUSBAND?", q)  # case and punctuation ignored
    assert not evidence_is_quote("", q)
    assert not evidence_is_quote("her husband drives", q)  # not word for word
    assert not evidence_is_quote("band", q)  # whole words only


def test_v3_tag_needs_quoted_evidence(tmp_path):
    _isolate(tmp_path)
    p = get_puzzle("after-the-gate")
    llm.set_client(FakeClient(host_answer={"reason": "r", "answer": "Yes", "evidence": "the pilot", "key_fact": 1}))
    assert ask(p, "Is he the pilot?", prompt_version="host_v3")["key_fact"] == 1
    llm.set_client(FakeClient(host_answer={"reason": "r", "answer": "Yes", "evidence": "he is the pilot", "key_fact": 1}))
    assert ask(p, "Does he work for the airline?", prompt_version="host_v3")["key_fact"] is None


def test_judge_counts_covered_facts(tmp_path):
    _isolate(tmp_path)
    llm.set_client(FakeClient(covered_ids={1, 3}))
    p = get_puzzle("silent-concert")
    res = judge(p, "The audience was deaf and the pianist saw them.")
    assert (res["covered"], res["contradicted"], res["score"], res["total"]) == ([1, 3], [], 2, 3)



def test_judge_needs_a_claim(tmp_path):
    """judge_v3 on: a fact marked covered with an empty claim does not count."""
    _isolate(tmp_path)
    llm.set_client(FakeClient(covered_ids={1, 2}, claim=""))
    p = get_puzzle("silent-concert")
    assert judge(p, "deaf hands waving", prompt_version="judge_v4")["covered"] == []
    assert judge(p, "deaf hands waving", prompt_version="judge_v2")["covered"] == [1, 2]
    llm.set_client(FakeClient(covered_ids={1, 2}, claim="hands waving"))
    assert judge(p, "deaf hands waving", prompt_version="judge_v4")["covered"] == []
    llm.set_client(FakeClient(covered_ids={1}, claim="They were deaf."))
    assert judge(p, "They were deaf.", prompt_version="judge_v4")["covered"] == [1]


def test_judge_v5_scores_stated_minus_contradicted(tmp_path):
    """judge_v5: +1 per fact stated, contradicted facts are reported but cost nothing; both need a written claim."""
    _isolate(tmp_path)
    p = get_puzzle("song-on-the-radio")
    llm.set_client(FakeClient(covered_ids={2, 3}, contradicted_ids={1}))
    res = judge(p, "She wrote the song herself ...", prompt_version="judge_v5")
    assert (res["covered"], res["contradicted"], res["score"]) == ([2, 3], [1], 2)
    llm.set_client(FakeClient(covered_ids={1}, contradicted_ids={2, 3}))
    assert judge(p, "another explanation", prompt_version="judge_v5")["score"] == 1
    llm.set_client(FakeClient(covered_ids={1}, contradicted_ids={2}, claim=""))
    res = judge(p, "a third explanation", prompt_version="judge_v5")
    assert (res["covered"], res["contradicted"], res["score"]) == ([], [], 0)

def test_repeat_check_rules():
    from puzzlehost.similar import is_repeat
    # same words, any similarity: a repeat (short texts get noisy embeddings)
    assert is_repeat("Did someone die?", "did someone DIE??", sim=0.0)
    # very similar, but a different ordinal / negation / number: not a repeat
    assert not is_repeat("Is the driver of the first bus her husband?", "Is the driver of the second bus her husband?", sim=0.99)
    assert not is_repeat("Did she read it?", "Didn't she read it?", sim=0.99)
    assert not is_repeat("Were there 4 people?", "Were there 5 people?", sim=0.99)
    assert is_repeat("Was the audience deaf?", "Were the people in the audience deaf?", sim=0.96)
    assert not is_repeat("Was the audience deaf?", "Were the people in the audience deaf?", sim=0.90)


def test_exact_repeat_needs_no_api_call(tmp_path):
    from puzzlehost.similar import find_repeat
    _isolate(tmp_path)
    fake = FakeClient()
    llm.set_client(fake)
    assert find_repeat("Was it raining?", ["Is she late?", "was it RAINING"]) == (1, 1.0)
    assert fake.calls == 0
    assert find_repeat("Anything", []) is None


def test_generated_puzzle_with_a_copied_fact_fails_before_costly_checks(tmp_path):
    from puzzlehost.generate import check, passed
    _isolate(tmp_path)
    fake = FakeClient()
    llm.set_client(fake)
    bad = {
        "id": "ai-test", "title": "Test", "difficulty": "easy", "rating": "mild",
        "scenario": "A man opens an umbrella indoors and smiles.",
        "solution": "He was testing a new umbrella.",
        "key_facts": [{"id": 1, "fact": "A man opens an umbrella indoors.", "hint": "h"}],
    }
    results = check(bad)
    assert [r["check"] for r in results] == ["form", "safety", "novelty"]  # judge, host and review never ran
    assert not results[0]["ok"] and "already in the scenario" in results[0]["detail"]
    assert not passed(results)


def test_too_obvious_needs_more_than_half_the_facts():
    from puzzlehost.generate import too_obvious
    assert not too_obvious(2, 1)  # one lucky fact of two is allowed
    assert too_obvious(2, 2) and too_obvious(3, 2) and too_obvious(4, 3)
    assert not too_obvious(3, 1) and not too_obvious(4, 2)


def test_generate_v3_plans_the_wrong_assumption_first():
    from puzzlehost.generate import SCHEMAS
    v3 = SCHEMAS["generate_v3"]
    assert list(v3["properties"])[0] == "misleading_assumption" and v3["required"][0] == "misleading_assumption"
    assert "misleading_assumption" not in SCHEMAS["generate_v2"]["properties"]
    assert "ask" not in SCHEMAS["generate_v1"]["properties"]["key_facts"]["items"]["properties"]


if __name__ == "__main__":
    import tempfile

    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as d:
                fn(*([Path(d)] if fn.__code__.co_argcount else []))
            print("passed", name)
