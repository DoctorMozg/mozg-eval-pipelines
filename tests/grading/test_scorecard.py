import pytest

from mozg_eval.grading.models import GradeResult, Verdict
from mozg_eval.grading.scorecard import Scorecard
from mozg_eval.spec.models import Arm
from mozg_eval.storage.base import TrialArm, TrialRecord


def trial(tid: str, case: str, arm: TrialArm = "with") -> TrialRecord:
    return TrialRecord(id=tid, run="r", case=case, arm=arm, repeat=1, driver="d", status="ok")


def grade(
    name: str, verdict: Verdict, score: float | None = None, arm: Arm = "both"
) -> GradeResult:
    return GradeResult(name=name, verdict=verdict, score=score, arm=arm)


WITH = [trial("w1", "a"), trial("w2", "b")]
WITHOUT = [trial("o1", "a", "without"), trial("o2", "b", "without")]
GRADES = {
    "w1": [
        grade("q.correct", "pass", 1.0),
        grade("q.scope", "pass"),
        grade("fired", "pass", arm="with"),
    ],
    "w2": [grade("q.correct", "pass", 0.5), grade("q.scope", "n/a")],
    "o1": [
        grade("q.correct", "fail", 0.0),
        grade("q.scope", "fail"),
        grade("fired", "fail", arm="with"),
    ],
    "o2": [grade("q.correct", "pass", 0.5), grade("q.scope", "pass")],
}


@pytest.fixture
def card() -> Scorecard:
    return Scorecard.of({"without": WITHOUT, "with": WITH}, GRADES, ablation=True)


class TestScorecard:
    def test_one_row_per_criterion_with_mean_credit_and_passes(self, card: Scorecard) -> None:
        rows = {row.name: [str(cell) for cell in row.cells] for row in card.rows}

        assert rows == {
            "q.correct": ["0.25 (1/2)", "0.75 (2/2)"],
            "q.scope": ["0.50 (1/2)", "1.00 (1/1)"],
        }

    def test_with_only_grades_count_outside_ablation(self) -> None:
        card = Scorecard.of({"with": WITH}, GRADES, ablation=False)

        assert [row.name for row in card.rows] == ["fired", "q.correct", "q.scope"]

    def test_delta_pairs_only_cases_graded_in_both_groups(self, card: Scorecard) -> None:
        header, correct, scope = card.lines()

        assert header.split() == ["criterion", "without", "with", "with", "vs", "without"]
        assert correct.endswith("+0.50 (95% CI +0.00 to +1.00, 2 cases)")
        assert scope.endswith("+1.00 (95% CI +1.00 to +1.00, 1 cases)")

    def test_group_without_any_grade_shows_a_dash(self) -> None:
        card = Scorecard.of({"with": WITH, "none": []}, GRADES, ablation=True)

        assert card.lines()[1].split()[-1] == "-"
