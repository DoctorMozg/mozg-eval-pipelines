"""Per-criterion results of a run, side by side for its arms or harnesses."""

from collections.abc import Mapping, Sequence
from statistics import fmean
from typing import Self

from mozg_eval.grading.compare import Comparison
from mozg_eval.grading.models import GradeResult
from mozg_eval.spec.models import StrictModel
from mozg_eval.storage.base import TrialRecord


class Cell(StrictModel):
    """One criterion in one group: credits per case, and passes over the trials it graded."""

    credits: dict[str, list[float]]
    passes: int
    graded: int

    @property
    def mean(self) -> float | None:
        values = [credit for case in self.credits.values() for credit in case]
        return fmean(values) if values else None

    def __str__(self) -> str:
        if self.mean is None:
            return "-"
        return f"{self.mean:.2f} ({self.passes}/{self.graded})"


class Row(StrictModel):
    name: str
    cells: list[Cell]


class Scorecard(StrictModel):
    """Groups in order, the first being the baseline that every other group is compared with."""

    groups: list[str]
    rows: list[Row]

    @classmethod
    def of(
        cls,
        groups: Mapping[str, Sequence[TrialRecord]],
        grades: Mapping[str, Sequence[GradeResult]],
        ablation: bool,
    ) -> Self:
        if not groups:
            raise ValueError("a scorecard needs at least one group of trials")
        names = sorted(
            {
                g.name
                for trials in groups.values()
                for t in trials
                for g in grades.get(t.id, [])
                # A with-only grade can't pass without the bundle, so it says nothing about value.
                if not ablation or g.arm == "both"
            }
        )
        rows = [
            Row(name=name, cells=[_cell(name, t, grades) for t in groups.values()])
            for name in names
        ]
        return cls(groups=list(groups), rows=rows)

    def lines(self) -> list[str]:
        width = max([len("criterion"), *(len(r.name) for r in self.rows)])
        baseline, *others = self.groups
        header = [f"{'criterion':<{width}}", *(f"{g:<14}" for g in self.groups)]
        header += [f"{g} vs {baseline}" for g in others]
        lines = ["  ".join(header).rstrip()]
        for row in self.rows:
            parts = [f"{row.name:<{width}}", *(f"{cell!s:<14}" for cell in row.cells)]
            parts += [_delta(cell, row.cells[0]) for cell in row.cells[1:]]
            lines.append("  ".join(parts).rstrip())
        return lines


def _cell(
    name: str, trials: Sequence[TrialRecord], grades: Mapping[str, Sequence[GradeResult]]
) -> Cell:
    credits: dict[str, list[float]] = {}
    passes = graded = 0
    for trial in trials:
        for grade in grades.get(trial.id, []):
            if grade.name != name or grade.verdict == "n/a":
                continue
            credits.setdefault(trial.case, []).append(grade.credit)
            graded += 1
            passes += grade.verdict == "pass"
    return Cell(credits=credits, passes=passes, graded=graded)


def _delta(cell: Cell, baseline: Cell) -> str:
    comparison = Comparison.of(cell.credits, baseline.credits)
    if not comparison.cases:
        return "-"
    low, high = comparison.bootstrap_ci()
    return (
        f"{comparison.mean_delta():+.2f} (95% CI {low:+.2f} to {high:+.2f}, "
        f"{len(comparison.cases)} cases)"
    )
