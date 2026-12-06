"""Head-to-head judging of two groups of a stored run, each pair asked in both orders."""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from mozg_eval.grading.compare import Comparison
from mozg_eval.grading.models import JudgeSpend
from mozg_eval.judge.grading import NotJudged, TrialJudge, evidence
from mozg_eval.judge.verdict import CriterionJudge, Preference
from mozg_eval.spec.models import Case, JudgeGrader
from mozg_eval.storage.base import TrialRecord
from mozg_eval.storage.config import Stores

log = logging.getLogger(__name__)

type Outcome = Literal["win", "loss", "tie"]
_CREDIT: dict[Outcome, float] = {"win": 1.0, "tie": 0.5, "loss": 0.0}


@dataclass(frozen=True)
class Pair:
    """One criterion on one pair of trials, from the treatment's side."""

    case: str
    criterion: str
    outcome: Outcome
    # Both orders picked a winner, but by position rather than by run: a sign of position bias.
    inconsistent: bool = False


@dataclass
class PairwiseResult:
    pairs: list[Pair] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # "case criterion" -> why
    spend: list[JudgeSpend] = field(default_factory=list)

    def lines(self, treatment: str, control: str) -> list[str]:
        lines = []
        for criterion in sorted({p.criterion for p in self.pairs}):
            pairs = [p for p in self.pairs if p.criterion == criterion]
            count = {o: sum(p.outcome == o for p in pairs) for o in _CREDIT}
            credits: dict[str, list[float]] = {}
            for pair in pairs:
                credits.setdefault(pair.case, []).append(_CREDIT[pair.outcome])
            # Against a coin flip: a win rate of 0.5 is no better than the control.
            parity = {case: [0.5] for case in credits}
            comparison = Comparison.of(credits, parity)
            low, high = comparison.bootstrap_ci()
            rate = 0.5 + comparison.mean_delta()
            line = (
                f"{criterion}: {treatment} wins {count['win']}, loses {count['loss']}, "
                f"ties {count['tie']}; win rate {rate:.2f} "
                f"(95% CI {0.5 + low:.2f} to {0.5 + high:.2f}) over {len(credits)} cases"
            )
            if flips := sum(p.inconsistent for p in pairs):
                line += f"; {flips} pairs flipped with the order"
            lines.append(line)
        lines += [f"skipped {what}: {why}" for what, why in sorted(self.skipped.items())]
        if not self.pairs:
            lines.append(f"no pair of {treatment} and {control} trials could be judged")
        return lines


def _outcome(forward: Preference, backward: Preference) -> tuple[Outcome, bool]:
    """Forward shows the treatment first, backward shows it second; only agreement wins."""
    if forward.winner == "first" and backward.winner == "second":
        return "win", False
    if forward.winner == "second" and backward.winner == "first":
        return "loss", False
    inconsistent = forward.winner == backward.winner != "tie"
    return "tie", inconsistent


class PairwiseJudger:
    def __init__(self, stores: Stores, ws: str, judge: TrialJudge) -> None:
        self.stores = stores
        self.ws = ws
        self.judge = judge

    async def compare(
        self,
        run_id: str,
        cases: Mapping[str, Case],
        treatment: Sequence[TrialRecord],
        control: Sequence[TrialRecord],
    ) -> PairwiseResult:
        """Pairs trials of a case by repeat; a repeat missing from either group is left out."""
        if missing := sorted({t.case for t in [*treatment, *control]} - cases.keys()):
            raise LookupError(f"run {run_id} has trials of cases not given: {', '.join(missing)}")
        result = PairwiseResult()
        for name, case in sorted(cases.items()):
            by_repeat = {t.repeat: t for t in control if t.case == name}
            for treated in sorted((t for t in treatment if t.case == name), key=lambda t: t.repeat):
                if (untreated := by_repeat.get(treated.repeat)) is not None:
                    await self._pair(run_id, case, (treated, untreated), result)
        log.info("pairwise run %s: %d judged pairs", run_id, len(result.pairs))
        return result

    async def _pair(
        self,
        run_id: str,
        case: Case,
        trials: tuple[TrialRecord, TrialRecord],
        into: PairwiseResult,
    ) -> None:
        """Trials are (treatment, control)."""
        payloads = [
            [e.payload async for e in self.stores.events.read(self.ws, run_id, t.id)]
            for t in trials
        ]
        for grader in (g for g in case.graders if isinstance(g, JudgeGrader)):
            judge = self.judge.judge_for(grader)
            if judge is None:
                into.skipped[f"{case.name} {grader.name}"] = (
                    "no judge model: pass --judge or set the grader's model"
                )
                continue
            try:
                ours, theirs = (evidence(grader, p, None) for p in payloads)
            except NotJudged as why:
                into.skipped[f"{case.name} {grader.name}"] = str(why)
                continue
            for name, criteria in grader.items().items():
                vote = await _vote(judge, criteria, ours, theirs)
                into.spend += vote.spend
                into.pairs.append(Pair(case.name, name, vote.outcome, vote.inconsistent))


@dataclass(frozen=True)
class _Vote:
    outcome: Outcome
    inconsistent: bool
    spend: list[JudgeSpend]


async def _vote(judge: CriterionJudge, criteria: list[str], ours: str, theirs: str) -> _Vote:
    """A checklist's items vote; more wins than losses wins the pair."""
    if ours == theirs:
        # Both orders would be the same question, so a judge could only reveal position bias.
        return _Vote("tie", False, [])
    outcomes: list[tuple[Outcome, bool]] = []
    spend: list[JudgeSpend] = []
    for criterion in criteria:
        forward = await judge.prefer(criterion, ours, theirs)
        backward = await judge.prefer(criterion, theirs, ours)
        spend += [j.spend for j in (forward, backward) if j.spend is not None]
        outcomes.append(_outcome(forward.verdict, backward.verdict))
    balance = sum(o == "win" for o, _ in outcomes) - sum(o == "loss" for o, _ in outcomes)
    outcome: Outcome = "win" if balance > 0 else "loss" if balance < 0 else "tie"
    return _Vote(outcome, any(flipped for _, flipped in outcomes), spend)
