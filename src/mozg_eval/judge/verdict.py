"""Verdicts, scores and preferences; a quote that isn't in what the judge read is sent back."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from mozg_eval.grading.models import JudgeSpend
from mozg_eval.judge.cache import JudgeCache

log = logging.getLogger(__name__)

# Shorter quotes, like a lone "a", occur in almost any text and so prove nothing.
MIN_QUOTE_CHARS = 8

_QUOTE_RULE = """\
- evidence_quote copies, word for word, the shortest passage of the evidence the answer rests on.
  Never paraphrase it."""

# Kept word for word: it is part of every cache key, so editing it re-bills every cached verdict.
INSTRUCTIONS = """\
You grade one run of a coding agent against a single criterion. The evidence holds what the agent
said and, depending on the criterion, what its tools returned.

- Write your reasoning first, then the verdict.
- The verdict is pass or fail when the evidence settles the criterion, and unknown when it doesn't.
- evidence_quote copies, word for word, the shortest passage of the evidence the verdict rests on.
  Never paraphrase it. Leave it empty only for unknown.
"""

SCORE_INSTRUCTIONS = f"""\
You score one run of a coding agent against a single criterion on the scale given with it. The
evidence holds what the agent said and, depending on the criterion, what its tools returned or the
patch it made.

- Write your reasoning first, then the level.
- The level is one of the scale's levels when the evidence settles it, and null when it doesn't.
  Pick the level whose description fits best; don't round up for effort.
{_QUOTE_RULE} Leave it empty only for a null level.
"""

PREFERENCE_INSTRUCTIONS = f"""\
You compare two runs of coding agents on the same task against a single criterion: the first run's
evidence and the second run's evidence.

- Write your reasoning first, then the winner.
- The winner is first or second when one run meets the criterion clearly better, and tie when they
  meet it equally well or the evidence doesn't separate them. Their order and length are no reason.
{_QUOTE_RULE} Quote the run that wins; leave it empty only for a tie.
"""


class Answer(BaseModel):
    """Field order is the order the model writes: reasoning first, so it argues before deciding."""

    reasoning: str

    @property
    def decided(self) -> bool:
        raise NotImplementedError

    @property
    def quote(self) -> str:
        raise NotImplementedError


class Verdict(Answer):
    verdict: Literal["pass", "fail", "unknown"]
    evidence_quote: str

    @property
    def decided(self) -> bool:
        return self.verdict != "unknown"

    @property
    def quote(self) -> str:
        return self.evidence_quote


class Score(Answer):
    level: int | None = Field(description="null when the evidence doesn't settle the criterion")
    evidence_quote: str

    @property
    def decided(self) -> bool:
        return self.level is not None

    @property
    def quote(self) -> str:
        return self.evidence_quote


class Preference(Answer):
    winner: Literal["first", "second", "tie"]
    evidence_quote: str

    @property
    def decided(self) -> bool:
        return self.winner != "tie"

    @property
    def quote(self) -> str:
        return self.evidence_quote


@dataclass
class JudgeContext:
    evidence: str
    levels: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Judgement[TAnswer: Answer]:
    verdict: TAnswer
    spend: JudgeSpend | None  # None on a cache hit


def _squashed(text: str) -> str:
    return " ".join(text.split())


def _evidence_is_real[TAnswer: Answer](ctx: RunContext[JudgeContext], answer: TAnswer) -> TAnswer:
    if (
        isinstance(answer, Score)
        and answer.level is not None
        and answer.level not in ctx.deps.levels
    ):
        raise ModelRetry(f"level {answer.level} is not on the scale {sorted(ctx.deps.levels)}")
    if not answer.decided:
        return answer
    quote = _squashed(answer.quote)
    if len(quote) < MIN_QUOTE_CHARS:
        raise ModelRetry(
            f"A decided answer needs an evidence_quote of at least {MIN_QUOTE_CHARS} "
            "characters, copied from the evidence."
        )
    if quote not in _squashed(ctx.deps.evidence):
        raise ModelRetry(f"Quote not found in the evidence: {answer.quote[:80]!r}")
    return answer


def render_scale(levels: Mapping[int, str]) -> str:
    return "\n".join(f"{level}: {text}" for level, text in sorted(levels.items()))


@dataclass(frozen=True)
class _Mode[TAnswer: Answer]:
    """One kind of question: its agent, its instructions and the answer a rejected run ends as."""

    agent: Agent[JudgeContext, TAnswer]
    instructions: str
    output: type[TAnswer]
    undecided: TAnswer

    @classmethod
    def build(cls, model: Model | str, instructions: str, undecided: TAnswer) -> "_Mode[TAnswer]":
        output = type(undecided)
        agent = Agent(
            model,
            output_type=output,
            deps_type=JudgeContext,
            instructions=instructions,
            retries={"output": 2},
        )
        agent.output_validator(_evidence_is_real)
        return cls(agent, instructions, output, undecided)


class CriterionJudge:
    """Judges criteria with one model; accepted answers are cached, rejected ones end undecided."""

    def __init__(self, model: Model | str, cache: JudgeCache) -> None:
        self.model = model if isinstance(model, str) else f"{model.system}:{model.model_name}"
        self.cache = cache
        self._verdicts = _Mode.build(
            model, INSTRUCTIONS, Verdict(reasoning="", verdict="unknown", evidence_quote="")
        )
        self._scores = _Mode.build(
            model, SCORE_INSTRUCTIONS, Score(reasoning="", level=None, evidence_quote="")
        )
        self._preferences = _Mode.build(
            model,
            PREFERENCE_INSTRUCTIONS,
            Preference(reasoning="", winner="tie", evidence_quote=""),
        )

    async def judge(self, criterion: str, evidence: str) -> Judgement[Verdict]:
        prompt = f"<criterion>\n{criterion}\n</criterion>\n<evidence>\n{evidence}\n</evidence>"
        return await self._run(self._verdicts, criterion, prompt, JudgeContext(evidence))

    async def score(
        self, criterion: str, levels: Mapping[int, str], evidence: str
    ) -> Judgement[Score]:
        scale = render_scale(levels)
        prompt = (
            f"<criterion>\n{criterion}\n</criterion>\n<scale>\n{scale}\n</scale>\n"
            f"<evidence>\n{evidence}\n</evidence>"
        )
        deps = JudgeContext(evidence, frozenset(levels))
        return await self._run(self._scores, f"{criterion}\n{scale}", prompt, deps)

    async def prefer(self, criterion: str, first: str, second: str) -> Judgement[Preference]:
        evidence = f"<first>\n{first}\n</first>\n<second>\n{second}\n</second>"
        prompt = f"<criterion>\n{criterion}\n</criterion>\n{evidence}"
        return await self._run(self._preferences, criterion, prompt, JudgeContext(evidence))

    async def _run[TAnswer: Answer](
        self, mode: _Mode[TAnswer], criterion: str, prompt: str, deps: JudgeContext
    ) -> Judgement[TAnswer]:
        key = JudgeCache.key(deps.evidence, criterion, self.model, mode.instructions)
        if cached := self.cache.get(key):
            log.debug("judge cache hit for %r", criterion[:60])
            return Judgement(mode.output.model_validate_json(cached), None)
        # Passed in so the spend of a rejected run, retries included, is still counted.
        usage = RunUsage()
        try:
            result = await mode.agent.run(prompt, deps=deps, usage=usage)
        except UnexpectedModelBehavior as exc:
            # Not cached: the next rejudge should give the model another chance.
            log.warning(
                "judge %s gave no acceptable answer on %r: %s", self.model, criterion[:60], exc
            )
            rejected = mode.undecided.model_dump() | {"reasoning": f"rejected: {exc}"}
            return Judgement(mode.output.model_validate(rejected), self._spend(usage))
        self.cache.put(key, result.output.model_dump_json())
        return Judgement(result.output, self._spend(usage))

    def _spend(self, usage: RunUsage) -> JudgeSpend:
        cost = None if usage.cost is None else float(usage.cost)
        return JudgeSpend(
            model=self.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
        )
