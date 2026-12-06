import asyncio
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from mozg_eval.judge.cache import JudgeCache
from mozg_eval.judge.verdict import CriterionJudge, Judgement, Verdict

EVIDENCE = "Title: The Harbour Wakes\nThe film holds no twist,\n  so the title promises none."
CRITERION = "PASS if the reply says the film holds no twist."


class ScriptedJudge:
    """A model that answers each request with the next of its verdicts and counts the requests."""

    def __init__(self, *quotes: str, verdict: str = "pass") -> None:
        self.quotes = list(quotes)
        self.verdict = verdict
        self.calls = 0

    def __call__(self, _messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        quote = self.quotes[min(self.calls, len(self.quotes) - 1)]
        self.calls += 1
        args = {"reasoning": "checked", "verdict": self.verdict, "evidence_quote": quote}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


@pytest.fixture
def cache(tmp_path: Path) -> JudgeCache:
    return JudgeCache(tmp_path / "judge-cache")


def judge(script: ScriptedJudge, cache: JudgeCache, criterion: str = CRITERION) -> Verdict:
    judged = CriterionJudge(FunctionModel(script), cache).judge(criterion, EVIDENCE)
    return asyncio.run(judged).verdict


class TestEvidence:
    def test_made_up_quote_is_retried_then_ends_unknown_and_uncached(
        self, cache: JudgeCache
    ) -> None:
        script = ScriptedJudge("The twist is that he never returns.")

        first = judge(script, cache)
        judge(script, cache)

        assert first.verdict == "unknown"
        assert script.calls == 6

    @pytest.mark.parametrize("short", ["", "a", "twist"])
    def test_too_short_quote_is_retried_until_a_real_one_comes(
        self, cache: JudgeCache, short: str
    ) -> None:
        script = ScriptedJudge(short, "The film holds no twist,")

        assert judge(script, cache).verdict == "pass"
        assert script.calls == 2

    def test_quote_matches_across_reflowed_whitespace(self, cache: JudgeCache) -> None:
        script = ScriptedJudge("holds no twist, so the title promises none.", verdict="fail")

        assert judge(script, cache).verdict == "fail"
        assert script.calls == 1

    def test_unknown_needs_no_quote(self, cache: JudgeCache) -> None:
        assert judge(ScriptedJudge("", verdict="unknown"), cache).verdict == "unknown"


class TestCache:
    def test_same_judgement_is_answered_from_the_cache(self, cache: JudgeCache) -> None:
        script = ScriptedJudge("The film holds no twist,")

        first = judge(script, cache)
        second = judge(script, cache)

        assert second == first
        assert script.calls == 1

    def test_another_criterion_is_judged_afresh(self, cache: JudgeCache) -> None:
        script = ScriptedJudge("The film holds no twist,")

        judge(script, cache)
        judge(script, cache, criterion="PASS if the title names the harbour.")

        assert script.calls == 2


class TestSpend:
    """A FunctionModel named after a real model is priced by genai-prices, like a real judge."""

    def judgement(self, script: ScriptedJudge, cache: JudgeCache) -> Judgement[Verdict]:
        model = FunctionModel(script, model_name="claude-haiku-4-5")
        return asyncio.run(CriterionJudge(model, cache).judge(CRITERION, EVIDENCE))

    def test_paid_call_reports_tokens_and_cost_and_a_cache_hit_costs_nothing(
        self, cache: JudgeCache
    ) -> None:
        script = ScriptedJudge("The film holds no twist,")

        paid = self.judgement(script, cache)
        cached = self.judgement(script, cache)

        assert paid.spend is not None
        assert paid.spend.input_tokens > 0
        assert (paid.spend.cost_usd or 0) > 0
        assert cached.spend is None

    def test_rejected_verdict_still_counts_every_retry(self, cache: JudgeCache) -> None:
        once = self.judgement(
            ScriptedJudge("The film holds no twist,"), JudgeCache(cache.root / "x")
        )
        rejected = self.judgement(ScriptedJudge("The twist is that he never returns."), cache)

        assert once.spend is not None
        assert rejected.spend is not None
        assert rejected.verdict.verdict == "unknown"
        assert rejected.spend.input_tokens > 2 * once.spend.input_tokens

    def test_unpriced_model_has_no_cost(self, cache: JudgeCache) -> None:
        script = ScriptedJudge("The film holds no twist,")
        judged = asyncio.run(
            CriterionJudge(FunctionModel(script), cache).judge(CRITERION, EVIDENCE)
        )

        assert judged.spend is not None
        assert judged.spend.cost_usd is None


class ScriptedAnswers:
    """A model that answers each request with the next of its argument sets."""

    def __init__(self, *answers: dict[str, object]) -> None:
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, _messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, dict(args))])


LEVELS = {1: "wrong", 3: "partly", 5: "right"}
QUOTE = "The film holds no twist,"


class TestScore:
    def test_level_off_the_scale_is_retried(self, cache: JudgeCache) -> None:
        script = ScriptedAnswers(
            {"reasoning": "r", "level": 4, "evidence_quote": QUOTE},
            {"reasoning": "r", "level": 5, "evidence_quote": QUOTE},
        )

        judged = asyncio.run(
            CriterionJudge(FunctionModel(script), cache).score(CRITERION, LEVELS, EVIDENCE)
        )

        assert (judged.verdict.level, script.calls) == (5, 2)

    def test_another_scale_is_judged_afresh(self, cache: JudgeCache) -> None:
        script = ScriptedAnswers({"reasoning": "r", "level": 3, "evidence_quote": QUOTE})
        judge = CriterionJudge(FunctionModel(script), cache)

        asyncio.run(judge.score(CRITERION, LEVELS, EVIDENCE))
        asyncio.run(judge.score(CRITERION, {**LEVELS, 3: "half right"}, EVIDENCE))

        assert script.calls == 2


class TestPrefer:
    def test_quote_may_come_from_the_second_run(self, cache: JudgeCache) -> None:
        script = ScriptedAnswers(
            {"reasoning": "r", "winner": "second", "evidence_quote": "returns a + b"}
        )

        judged = asyncio.run(
            CriterionJudge(FunctionModel(script), cache).prefer(
                CRITERION, "returns a - b", "returns a + b"
            )
        )

        assert (judged.verdict.winner, script.calls) == ("second", 1)

    def test_made_up_quote_ends_as_a_tie(self, cache: JudgeCache) -> None:
        script = ScriptedAnswers(
            {"reasoning": "r", "winner": "first", "evidence_quote": "never written by either"}
        )

        judged = asyncio.run(
            CriterionJudge(FunctionModel(script), cache).prefer(CRITERION, "one run", "other run")
        )

        assert judged.verdict.winner == "tie"
        assert judged.verdict.reasoning.startswith("rejected:")
