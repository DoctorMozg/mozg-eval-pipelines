"""What a grader says about one trial; stored by the ResultStore, read by stats and reports."""

from typing import Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt

from mozg_eval.spec.models import Arm, StrictModel

type Verdict = Literal["pass", "fail", "n/a"]


class GradeResult(StrictModel):
    name: str
    verdict: Verdict
    detail: str = ""
    weight: float = 1.0
    arm: Arm = "both"
    score: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="partial credit from a judge's scale; None counts the verdict",
    )

    @property
    def credit(self) -> float:
        """What the grade adds to a score: its scale score, else 1 for pass and 0 for fail."""
        if self.score is not None:
            return self.score
        return 1.0 if self.verdict == "pass" else 0.0


class JudgeSpend(StrictModel):
    """What one judge call cost; a cache hit costs nothing and has no row."""

    model: str
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cost_usd: NonNegativeFloat | None = Field(description="None when the price is unknown")
