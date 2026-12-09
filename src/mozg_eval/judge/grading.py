"""Grades a case's `judge` graders from a trial's events, and from files while they exist."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Self

from pydantic_ai import UserError
from pydantic_ai.models import Model

from mozg_eval.events.models import FileChange, Payload, WorkspaceDiff
from mozg_eval.grading.graders import event_texts
from mozg_eval.grading.models import GradeResult, JudgeSpend
from mozg_eval.grading.models import Verdict as GradeVerdict
from mozg_eval.judge.cache import JudgeCache
from mozg_eval.judge.verdict import CriterionJudge, Score, Verdict
from mozg_eval.spec.models import Case, FileTarget, JudgeGrader, Scale


class NotJudged(Exception):
    """Why a grader's evidence can't be read for this trial; its grades end n/a."""


def evidence(grader: JudgeGrader, payloads: Sequence[Payload], workspace: Path | None) -> str:
    """The text the judge reads; raises NotJudged when it is gone or was never recorded."""
    if grader.focus == "diff":
        diff = next((p for p in payloads if isinstance(p, WorkspaceDiff)), None)
        if diff is None:
            raise NotJudged("no workspace diff was recorded")
        return diff.patch + ("\n[patch truncated]" if diff.truncated else "")
    if grader.focus == "created_files" or isinstance(grader.focus, FileTarget):
        if workspace is None:
            raise NotJudged("the judge reads files, and the trial's workspace is gone")
        if isinstance(grader.focus, FileTarget):
            path = workspace / grader.focus.file
            return path.read_text(errors="replace") if path.is_file() else ""
        created = [p.path for p in payloads if isinstance(p, FileChange) and p.change == "created"]
        return "\n\n".join(f"{path}:\n{Path(path).read_text(errors='replace')}" for path in created)
    return "\n\n".join(event_texts(grader.focus, payloads))


def _verdicts(grader: JudgeGrader, name: str, verdicts: list[Verdict]) -> GradeResult:
    found = {v.verdict for v in verdicts}
    verdict: GradeVerdict = "fail" if "fail" in found else "n/a" if "unknown" in found else "pass"
    detail = "; ".join(
        f"{i}. {v.verdict}: {v.evidence_quote[:80] or v.reasoning[:80]!r}"
        for i, v in enumerate(verdicts, 1)
    )
    return GradeResult(
        name=name, verdict=verdict, detail=detail, weight=grader.weight, arm=grader.arm
    )


def _scores(grader: JudgeGrader, scale: Scale, name: str, scores: list[Score]) -> GradeResult:
    """Fails when any item is below pass_at; scores the mean level once every item is decided."""
    levels = [s.level for s in scores if s.level is not None]
    verdict: GradeVerdict
    if any(level < scale.pass_at for level in levels):
        verdict = "fail"
    elif len(levels) < len(scores):
        verdict = "n/a"
    else:
        verdict = "pass"
    score = None
    if len(levels) == len(scores):
        score = fmean(scale.normalized(level) for level in levels)
    detail = "; ".join(
        f"{i}. level {s.level if s.level is not None else 'unknown'}: "
        f"{s.evidence_quote[:80] or s.reasoning[:80]!r}"
        for i, s in enumerate(scores, 1)
    )
    return GradeResult(
        name=name,
        verdict=verdict,
        detail=detail,
        weight=grader.weight,
        arm=grader.arm,
        score=score,
    )


@dataclass(frozen=True)
class JudgedTrial:
    grades: list[GradeResult] = field(default_factory=list)
    spend: list[JudgeSpend] = field(default_factory=list)


class JudgeSetupError(ValueError):
    """A judge model that can't be used, such as an unknown name or a missing API key."""


# Model families by a name fragment; the vendor prefix alone misses openrouter:anthropic/...
_FAMILIES = {
    "anthropic": ("anthropic", "claude"),
    "openai": ("openai", "gpt-", "codex"),
    "google": ("google", "gemini"),
}


def model_family(model: str) -> str | None:
    lowered = model.lower()
    return next((f for f, marks in _FAMILIES.items() if any(m in lowered for m in marks)), None)


class TrialJudge:
    """A grader's own `model` wins over the default; no model at all leaves the grade n/a."""

    def __init__(self, default: CriterionJudge | None, named: Mapping[str, CriterionJudge]) -> None:
        self.default = default
        self.named = named

    @classmethod
    def for_cases(
        cls, cases: Iterable[Case], default: Model | str | None, cache: JudgeCache
    ) -> Self:
        """Builds every judge the cases use up front, so a missing API key stops the run early."""
        graders = [g for c in cases for g in c.graders if isinstance(g, JudgeGrader)]
        models = {g.model for g in graders if g.model}
        # An unused default is never built, so its key isn't needed for a suite with no judging.
        if not any(not g.model for g in graders):
            default = None
        try:
            named = {model: CriterionJudge(model, cache) for model in sorted(models)}
            return cls(None if default is None else CriterionJudge(default, cache), named)
        except UserError as exc:
            raise JudgeSetupError(str(exc)) from exc

    async def grade(
        self, case: Case, payloads: Sequence[Payload], workspace: Path | None
    ) -> JudgedTrial:
        judged = JudgedTrial()
        for grader in case.graders:
            if isinstance(grader, JudgeGrader):
                await self._grade(grader, payloads, workspace, judged)
        return judged

    def families(self) -> set[str]:
        judges = [self.default, *self.named.values()]
        return {f for j in judges if j is not None and (f := model_family(j.model)) is not None}

    def judge_for(self, grader: JudgeGrader) -> CriterionJudge | None:
        return self.named[grader.model] if grader.model else self.default

    async def _grade(
        self,
        grader: JudgeGrader,
        payloads: Sequence[Payload],
        workspace: Path | None,
        into: JudgedTrial,
    ) -> None:
        judge = self.judge_for(grader)

        def not_judged(why: str) -> None:
            into.grades.extend(
                GradeResult(
                    name=name, verdict="n/a", detail=why, weight=grader.weight, arm=grader.arm
                )
                for name in grader.items()
            )

        if judge is None:
            return not_judged("no judge model: pass --judge or set the grader's model")
        if grader.baseline is not None:
            return not_judged("judging against a baseline isn't built yet")
        try:
            text = evidence(grader, payloads, workspace)
        except NotJudged as why:
            return not_judged(str(why))
        for name, criteria in grader.items().items():
            if grader.scale is None:
                verdicts = [await judge.judge(item, text) for item in criteria]
                into.grades.append(_verdicts(grader, name, [j.verdict for j in verdicts]))
                into.spend.extend(j.spend for j in verdicts if j.spend is not None)
            else:
                levels = grader.scale.levels
                scores = [await judge.score(item, levels, text) for item in criteria]
                into.grades.append(_scores(grader, grader.scale, name, [j.verdict for j in scores]))
                into.spend.extend(j.spend for j in scores if j.spend is not None)
        return None


def merged(grades: Sequence[GradeResult], judged: Sequence[GradeResult]) -> list[GradeResult]:
    """Grades with the judge's in place of those of the same name; new criteria come last."""
    by_name = {g.name: g for g in judged}
    known = {g.name for g in grades}
    return [by_name.get(g.name, g) for g in grades] + [g for g in judged if g.name not in known]
