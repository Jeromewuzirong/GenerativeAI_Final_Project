"""A stand-in for the OpenAI client that makes no network calls.

Used by the offline tests, and by the app when PUZZLEHOST_OFFLINE=1 so the interface can be
checked without spending API credit. Its answers are canned and say nothing about the puzzle.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace


class FakeClient:
    def __init__(self, host_answer: dict | None = None, covered_ids: set[int] | None = None, claim: str = "an offline stub claim",
                 contradicted_ids: set[int] | None = None, failed_steps: set[str] | None = None,
                 self_check_problems: dict[str, str] | None = None):
        self.host_answer = host_answer or {"reason": "offline stub", "answer": "Irrelevant", "key_fact": None}
        self.covered_ids = covered_ids or set()
        self.contradicted_ids = contradicted_ids or set()
        self.claim = claim  # written for covered facts; "" lets tests hit the empty-claim check
        self.failed_steps = failed_steps or set()  # self-check steps that fail
        self.self_check_problems = self_check_problems or {}  # revise_v3: {step: severity}
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.embeddings = SimpleNamespace(create=self._embed)
        self.moderations = SimpleNamespace(create=self._moderate)

    @staticmethod
    def _vector(text: str, dim: int = 64) -> list[float]:
        """A bag-of-words hash vector: same words give the same vector, so similarity checks work offline."""
        v = [0.0] * dim
        for w in re.findall(r"[a-z0-9']+", text.lower()):
            v[sum(map(ord, w)) % dim] += 1.0
        return v

    def _embed(self, *, model, input):
        self.calls += 1
        data = [SimpleNamespace(embedding=self._vector(t)) for t in input]
        return SimpleNamespace(data=data, usage=SimpleNamespace(prompt_tokens=5 * len(input), total_tokens=5 * len(input)))

    def _moderate(self, *, model, input):
        return SimpleNamespace(results=[SimpleNamespace(flagged=False, categories={})])

    def _create(self, *, model, messages, response_format, **kwargs):
        self.calls += 1
        name = response_format["json_schema"]["name"]
        if name == "host_answer":
            payload = self.host_answer
        elif name == "first_guess":
            payload = {"guess": "An offline stub guess."}
        elif name == "self_check":
            steps = response_format["json_schema"]["schema"]["required"][:-1]
            payload = {**{s: {"reason": "offline stub", "pass": s not in self.failed_steps} for s in steps},
                       "problems": [f"{s}: offline stub" for s in steps if s in self.failed_steps]}
        elif name == "self_check_v3":
            payload = {"problems": [{"step": s, "problem": "offline stub", "severity": sev}
                                    for s, sev in sorted(self.self_check_problems.items())]}
        else:
            ids = [int(i) for i in re.findall(r"^(\d+)\. ", messages[0]["content"], flags=re.M)]
            item = response_format["json_schema"]["schema"]["properties"]["facts"]["items"]["properties"]
            facts = []
            for i in ids:
                hit = i in self.covered_ids or i in self.contradicted_ids
                f = {"id": i, "claim": self.claim if hit else "", "reason": "offline stub"}
                if "status" in item:  # judge_v5 on
                    f["status"] = "stated" if i in self.covered_ids else "contradicted" if i in self.contradicted_ids else "absent"
                else:
                    f["covered"] = i in self.covered_ids
                facts.append(f)
            payload = {"facts": facts}
        usage = SimpleNamespace(
            prompt_tokens=100, completion_tokens=20, prompt_tokens_details=SimpleNamespace(cached_tokens=0)
        )
        message = SimpleNamespace(content=json.dumps(payload))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)
