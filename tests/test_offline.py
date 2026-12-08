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
    assert [r["check"] for r in results] == ["form", "overlap", "safety", "novelty"]  # judge, host and review never ran
    assert not results[0]["ok"] and "already in the scenario" in results[0]["detail"]
    assert not passed(results)


def test_repeat_theme_changes_the_request_and_known_puzzles_are_not_saved(tmp_path):
    from puzzlehost import generate as g
    saved = g.GENERATED_PATH, g.REJECTED_PATH
    g.GENERATED_PATH, g.REJECTED_PATH = tmp_path / "generated.json", tmp_path / "rejected.json"
    try:
        _check_repeat_theme(g)
    finally:
        g.GENERATED_PATH, g.REJECTED_PATH = saved


def _check_repeat_theme(g) -> None:
    import json
    first = g._request("dog", [])
    assert first == "<theme>dog</theme>"  # unchanged, so cached evaluation runs still repeat
    assert g._request("dog", ["A dog barks at night."]) != first
    bad = {"id": "ai-x", "theme": "Dog", "scenario": "A dog barks at night.", "solution": "s", "key_facts": []}
    g.REJECTED_PATH.write_text(json.dumps([bad]), encoding="utf-8")
    assert g.earlier_scenarios("  dog ") == ["A dog barks at night."]
    assert g.known_status({"scenario": "a dog  barks at night."}) == "rejected"
    assert g.known_status({"scenario": "A cat sleeps."}) is None


def test_overlap_rejects_a_solution_that_repeats_the_scenario():
    from puzzlehost.generate import overlap_result, draft_problems, _feedback
    scenario = "A teacher brings a cake to class but stops the students from eating it."
    repeat = {"scenario": scenario, "solution": "The teacher brings a cake to class and stops the students eating it.",
              "key_facts": [{"fact": "The teacher stops the students.", "hint": "h", "ask": "Why?"},
                            {"fact": "The cake is a planet model.", "hint": "h", "ask": "What is it for?"}]}
    assert not overlap_result(repeat)[0]
    good = {**repeat, "solution": "The cake was made of painted foam: a model of the solar system for a science lesson."}
    assert overlap_result({**good, "key_facts": good["key_facts"][1:]})[0]
    problems = draft_problems(repeat)
    assert any(p.startswith("overlap") for p in problems)
    assert "<problems>" in _feedback(repeat, problems) and scenario in _feedback(repeat, problems)


def test_every_bank_solution_passes_the_overlap_rule_for_solutions():
    from puzzlehost.generate import SOLUTION_NEW_MIN, bank, overlap
    assert all(overlap(p)[1] >= SOLUTION_NEW_MIN for p in bank())


def test_generate_v7_writes_three_ideas_first():
    from puzzlehost.generate import SCHEMAS
    order = list(SCHEMAS["generate_v7"]["properties"])
    assert order[:3] == ["ideas", "chosen", "choice_reason"] and order.index("solution") < order.index("scenario")


def test_too_obvious_needs_more_than_half_the_facts():
    from puzzlehost.generate import too_obvious
    assert not too_obvious(2, 1)  # one lucky fact of two is allowed
    assert too_obvious(2, 2) and too_obvious(3, 2) and too_obvious(4, 3)
    assert not too_obvious(3, 1) and not too_obvious(4, 2)


def test_generate_v5_writes_the_story_before_the_scenario():
    from puzzlehost.generate import SCHEMAS
    order = list(SCHEMAS["generate_v5"]["properties"])
    assert order.index("solution") < order.index("scenario") < order.index("clue_explanations") < order.index("key_facts")
    assert order[0] == "misdirection"


def test_generate_v6_follows_the_guide_order():
    from puzzlehost.generate import SCHEMAS
    order = list(SCHEMAS["generate_v6"]["properties"])
    assert order[0] == "twist"
    assert order.index("draft_scenario") < order.index("self_check") < order.index("scenario") < order.index("hints")
    assert "<<EXAMPLES>>" not in (Path(__file__).resolve().parent.parent / "prompts" / "generate_v6.md").read_text(encoding="utf-8")


def test_review_v2_needs_three_stars_logic_and_aha():
    from puzzlehost.generate import review2_result

    def rv(scores, aha=True, suitable=True):
        d = {k: {"reason": "r", "score": s} for k, s in zip(["logic", "fun", "twist", "fairness", "concise"], scores)}
        return {**d, "aha": {"reason": "r", "pass": aha}, "suitable": {"reason": "r", "pass": suitable}}

    assert review2_result(rv([3, 3, 3, 3, 3]))[0]
    assert not review2_result(rv([3, 3, 3, 3, 3], aha=False))[0]
    assert not review2_result(rv([2, 5, 5, 5, 5]))[0]  # high scores cannot make up for broken logic
    assert not review2_result(rv([3, 2, 2, 3, 3]))[0]  # 2.55 < 3
    assert not review2_result(rv([5, 5, 5, 5, 5], suitable=False))[0]


def test_self_check_gate_rejects_on_any_problem(tmp_path):
    from puzzlehost.generate import SELF_CHECK_STEPS, self_check
    puzzle = {"title": "T", "scenario": "S.", "solution": "A.", "key_facts": [{"id": 1, "fact": "F.", "hint": "h"}]}
    _isolate(tmp_path)
    llm.set_client(FakeClient())
    assert all(self_check(puzzle)[s]["pass"] for s in SELF_CHECK_STEPS)
    (tmp_path / "b").mkdir()
    _isolate(tmp_path / "b")
    llm.set_client(FakeClient(failed_steps={"logic"}))
    out = self_check(puzzle)
    assert not out["logic"]["pass"] and out["problems"]


def test_self_check_v3_rejects_only_must_fix(tmp_path):
    from puzzlehost.generate import self_check3
    puzzle = {"title": "T", "scenario": "S.", "solution": "A.", "key_facts": [{"id": 1, "fact": "F.", "hint": "h"}]}

    def gate(problems, sub):
        (tmp_path / sub).mkdir()
        _isolate(tmp_path / sub)
        llm.set_client(FakeClient(self_check_problems=problems))
        found = self_check3(puzzle)
        return not [x for x in found if x["severity"] == "must_fix"]

    assert gate({}, "a")
    assert gate({"read_aloud": "could_improve"}, "b")
    assert not gate({"read_aloud": "could_improve", "play": "must_fix"}, "c")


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
