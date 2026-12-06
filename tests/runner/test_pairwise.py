import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from mozg_eval.judge.cache import JudgeCache
from mozg_eval.judge.verdict import CriterionJudge, Preference
from mozg_eval.runner.pairwise import Pair, PairwiseResult, _outcome, _vote


def prefer(winner: str) -> Preference:
    return Preference.model_validate({"reasoning": "r", "winner": winner, "evidence_quote": "q"})


class TestOutcome:
    @pytest.mark.parametrize(
        ("forward", "backward", "expected"),
        [
            ("first", "second", ("win", False)),
            ("second", "first", ("loss", False)),
            ("first", "first", ("tie", True)),
            ("second", "second", ("tie", True)),
            ("first", "tie", ("tie", False)),
            ("tie", "tie", ("tie", False)),
        ],
    )
    def test_only_a_winner_both_orders_agree_on_counts(
        self, forward: str, backward: str, expected: tuple[str, bool]
    ) -> None:
        assert _outcome(prefer(forward), prefer(backward)) == expected


class TestLines:
    def test_win_rate_counts_ties_as_half_and_reports_flips(self) -> None:
        result = PairwiseResult(
            pairs=[
                Pair("a", "q.correct", "win"),
                Pair("b", "q.correct", "tie", inconsistent=True),
                Pair("c", "q.correct", "loss"),
                Pair("d", "q.correct", "win"),
            ]
        )

        [line] = result.lines("with", "without")

        assert line.startswith("q.correct: with wins 2, loses 1, ties 1; win rate 0.62 (95% CI ")
        assert line.endswith("over 4 cases; 1 pairs flipped with the order")

    def test_nothing_judged_says_so_with_the_reasons(self) -> None:
        result = PairwiseResult(skipped={"c q": "no workspace diff was recorded"})

        assert result.lines("with", "without") == [
            "skipped c q: no workspace diff was recorded",
            "no pair of with and without trials could be judged",
        ]


@pytest.fixture
def picking(tmp_path: Path) -> Callable[..., CriterionJudge]:
    """A judge naming the next winner per call; it quotes text both runs hold."""

    def make(*winners: str) -> CriterionJudge:
        given = iter(winners)

        def answer(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            args = {"reasoning": "r", "winner": next(given), "evidence_quote": "returns a + b"}
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

        return CriterionJudge(FunctionModel(answer), JudgeCache(tmp_path / "jc"))

    return make


class TestVote:
    def test_treatment_picked_in_both_orders_wins(
        self, picking: Callable[..., CriterionJudge]
    ) -> None:
        judge = picking("first", "second")

        vote = asyncio.run(_vote(judge, ["correct"], "returns a + b", "returns a - b"))

        assert (vote.outcome, vote.inconsistent, len(vote.spend)) == ("win", False, 2)

    def test_checklist_items_split_one_each_is_a_tie(
        self, picking: Callable[..., CriterionJudge]
    ) -> None:
        # The first item goes to the treatment in both orders, the second to the control.
        judge = picking("first", "second", "second", "first")

        vote = asyncio.run(_vote(judge, ["a", "b"], "returns a + b", "returns a + b, a - b"))

        assert (vote.outcome, vote.inconsistent) == ("tie", False)
