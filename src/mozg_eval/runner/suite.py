"""Runs a suite's cases on one driver: a fresh workspace and HOME per trial, results stored."""

import asyncio
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

from pydantic import JsonValue

from mozg_eval.drivers.protocol import AgentError, Driver, Limits, TrialRequest
from mozg_eval.events.models import End, EndStatus, Event, Payload, SkillActivated, Usage
from mozg_eval.grading.graders import TrialGrader
from mozg_eval.grading.models import GradeResult, JudgeSpend
from mozg_eval.grading.support import DriverSupport
from mozg_eval.judge.grading import TrialJudge, merged
from mozg_eval.runner.checks import WorkspaceChecks, needs_workspace, snapshot
from mozg_eval.runner.diff import GitError, WorkspaceDiffer
from mozg_eval.runner.settings import resolve_settings
from mozg_eval.runner.trial import CostGuard, Guard, SpendCap, TrialRunner
from mozg_eval.spec.harness import Harness
from mozg_eval.spec.loader import CaseLoader
from mozg_eval.spec.models import Case, reads_diff
from mozg_eval.storage.base import ArtifactRef, RunRecord, TrialArm, TrialRecord, new_id
from mozg_eval.storage.config import Stores

log = logging.getLogger(__name__)

CASE_DIR_ENV = "MZEVAL_CASE_DIR"

# Files a driver leaves in its raw dir; each is stored as an artifact of the trial when present.
TRIAL_ARTIFACTS = ("raw.jsonl", "stderr.log")

# (home, raw_dir) -> a driver for one trial; drivers keep per-trial process state.
type DriverFactory = Callable[[Path, Path], Driver]
# Builds the suite's judges once its cases are loaded, before any trial starts.
type JudgeFactory = Callable[[Sequence[Case]], TrialJudge]


class FixtureError(RuntimeError):
    pass


class NoCaseSelected(ValueError):
    pass


@dataclass(frozen=True)
class CaseFilter:
    """Picks cases by name glob (--case) and tag (--tag); each kind that is given must match."""

    names: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def matches(self, case: Case) -> bool:
        if self.names and not any(fnmatchcase(case.name, name) for name in self.names):
            return False
        return not self.tags or not set(self.tags).isdisjoint(case.tags)

    def __str__(self) -> str:
        return " ".join([*(f"--case {n}" for n in self.names), *(f"--tag {t}" for t in self.tags)])


@dataclass(frozen=True)
class RunOptions:
    ablation: bool = False
    select: CaseFilter = CaseFilter()
    jobs: int = 1  # trials that run side by side, each in its own temp HOME and workspace
    max_cost_usd: float | None = None  # agent and judge spend; no trial starts once it is reached
    # Every case runs once per entry; None is the agent's bare setup, the default.
    harnesses: tuple[Harness | None, ...] = ()


@dataclass(frozen=True)
class PlannedTrial:
    case_dir: Path
    case: Case
    arm: TrialArm
    repeat: int
    harness: Harness | None = None


@dataclass(frozen=True)
class TrialSummary:
    case: str
    record: TrialRecord
    grades: list[GradeResult]
    skills: list[str] = field(default_factory=list)
    judge_spend: list[JudgeSpend] = field(default_factory=list)


@dataclass(frozen=True)
class SuiteResult:
    run: RunRecord
    trials: list[TrialSummary]
    skipped: dict[str, str] = field(default_factory=dict)  # case name -> why it didn't run
    not_started: int = 0  # trials left out once the spend cap was reached
    capped: bool = False  # the spend cap cancelled a trial or kept one from starting


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    yield path.read_bytes()


async def _exec(*argv: str, cwd: Path, env: Mapping[str, str] | None = None) -> None:
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await process.communicate()
    if process.returncode != 0:
        raise FixtureError(f"{' '.join(argv)} exited with {process.returncode}: {out.decode()}")


def _outcome(events: list[Event]) -> tuple[EndStatus, float | None]:
    end = next(e.payload for e in reversed(events) if isinstance(e.payload, End))
    costs = [
        e.payload.cost_usd
        for e in events
        if isinstance(e.payload, Usage) and e.payload.cost_usd is not None
    ]
    return end.status, sum(costs) if costs else None


class SuiteRunner:
    def __init__(
        self,
        stores: Stores,
        support: DriverSupport,
        make_driver: DriverFactory,
        ws: str,
        overrides: Mapping[str, JsonValue],
        make_judge: JudgeFactory,
    ) -> None:
        self.stores = stores
        self.support = support
        self.driver_name = support.driver
        self.make_driver = make_driver
        self.ws = ws
        self.overrides = overrides
        self.make_judge = make_judge

    @staticmethod
    def arms(case: Case, ablation: bool) -> list[TrialArm]:
        """The without arm runs only when the case loads a bundle and grades it in both arms."""
        both = case.expect.skill is not None and case.expect.arm == "both"
        if ablation and case.bundle and (both or any(g.arm == "both" for g in case.graders)):
            return ["with", "without"]
        if ablation:
            log.warning("%s: no bundle or no arm-both grader, so no without arm", case.name)
        return ["with"]

    async def run(
        self, case_files: Sequence[Path], options: RunOptions = RunOptions()
    ) -> SuiteResult:
        for harness in filter(None, options.harnesses):
            if gap := self.support.harness_gap(harness):
                raise AgentError(gap)
        loader = CaseLoader()
        # Absolute, because the fixture runs from the trial's own workspace.
        loaded = [(path.parent.resolve(), loader.load(path)) for path in case_files]
        cases = [(case_dir, case) for case_dir, case in loaded if options.select.matches(case)]
        if not cases:
            raise NoCaseSelected(f"no case matches {options.select}")
        judge = self.make_judge([case for _, case in cases])
        run = RunRecord(id=new_id(), started_at=datetime.now(UTC), trigger="local")
        self.stores.results.add_run(self.ws, run)
        log.info("run %s: %d cases on %s", run.id, len(cases), self.driver_name)
        skipped: dict[str, str] = {}
        planned: list[PlannedTrial] = []
        setups: tuple[Harness | None, ...] = options.harnesses or (None,)
        for case_dir, case in cases:
            if reason := self.support.skip_reason(case):
                log.warning("skipping %s: %s", case.name, reason)
                skipped[case.name] = reason
                continue
            execution = case.execution.model_copy(update=self.overrides)
            for setup in setups:
                for arm in self.arms(case, options.ablation):
                    planned += [
                        PlannedTrial(case_dir, case, arm, repeat, setup)
                        for repeat in range(1, execution.runs + 1)
                    ]
        slots = asyncio.Semaphore(options.jobs)
        cap = None if options.max_cost_usd is None else SpendCap(options.max_cost_usd)

        async def trial(item: PlannedTrial) -> TrialSummary | None:
            async with slots:
                if cap is not None and cap.reached():
                    return None
                return await self._trial(run, judge, item, cap)

        # A task group cancels the trials still running when one fails, such as on a fixture error.
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(trial(item)) for item in planned]
        except* (FixtureError, AgentError) as failed:
            raise failed.exceptions[0] from None
        done = [task.result() for task in tasks]
        trials = [summary for summary in done if summary is not None]
        not_started = done.count(None)
        capped = not_started > 0 or (cap is not None and cap.tripped)
        if capped:
            log.warning("spend cap reached: %d trials not started", not_started)
        return SuiteResult(run, trials, skipped, not_started, capped)

    async def _trial(
        self, run: RunRecord, judge: TrialJudge, item: PlannedTrial, cap: SpendCap | None
    ) -> TrialSummary:
        case_dir, case, arm, repeat, harness = (
            item.case_dir,
            item.case,
            item.arm,
            item.repeat,
            item.harness,
        )
        execution = case.execution.model_copy(update=self.overrides)
        trial_id = new_id()
        # The temp dir holds the workspace and the HOME with linked credentials; both go with it.
        with tempfile.TemporaryDirectory(prefix="mzeval-") as tmp:
            workspace, home, raw_dir = Path(tmp, "ws"), Path(tmp, "home"), Path(tmp, "raw")
            workspace.mkdir()
            home.mkdir()
            await _exec("git", "init", "-q", ".", cwd=workspace)
            # Fixtures and checks may read files kept beside the case, such as hidden tests;
            # the agent never gets this variable.
            check_env = os.environ | {"HOME": str(home), CASE_DIR_ENV: str(case_dir)}
            if case.fixture:
                await _exec("bash", str(case_dir / case.fixture), cwd=workspace, env=check_env)
            before = snapshot(workspace)
            differ = WorkspaceDiffer(workspace, Path(tmp)) if reads_diff(case) else None
            if differ is not None:
                try:
                    await differ.mark_base()
                except GitError as exc:
                    raise FixtureError(
                        f"{case.name}: can't record the workspace's base: {exc}"
                    ) from exc
            bundle = [] if arm == "without" else [(case_dir / p).resolve() for p in case.bundle]
            # The harness is the setup under test, so its plugins stay in both ablation arms.
            plugins = [*bundle, *(harness.plugins if harness else ())]
            request = TrialRequest(
                trial=trial_id,
                prompt=execution.prompt,
                workspace=str(workspace),
                env=execution.env,
                plugins=[str(plugin) for plugin in plugins],
                tools=execution.tools,
                model=execution.model,
                append_system_prompt=execution.append_system_prompt,
                harness=str(harness.root.resolve()) if harness else None,
                limits=Limits(max_turns=execution.max_turns, timeout_s=execution.timeout_s),
            )
            # Every driver enforces max_turns itself; Claude counts it per segment of a session.
            guards: list[Guard] = []
            if cap is not None:
                guards.append(CostGuard(cap))
            runner = TrialRunner(
                self.ws, run.id, self.make_driver(home, raw_dir), self.stores.events, guards
            )
            events = await runner.run(request, resolve_settings(case.execution, self.overrides))
            # Taken before the checks, so files a test command writes never show in the patch.
            diff = None if differ is None else await differ.diff()
            checks = WorkspaceChecks(workspace, before, check_env)
            post_run: list[Payload] = [*checks.changes()]
            post_run += [await checks.check(g) for g in case.graders if needs_workspace(g)]
            if diff is not None:
                post_run.append(diff)
            for payload in post_run:
                await runner.append(trial_id, payload)
            judged = await judge.grade(case, [e.payload for e in events], workspace)
            if cap is not None:
                cap.add(sum(spend.cost_usd or 0.0 for spend in judged.spend))
            for name in TRIAL_ARTIFACTS:
                if (raw_dir / name).exists():
                    ref = ArtifactRef(run=run.id, trial=trial_id, name=name)
                    await self.stores.artifacts.put(self.ws, ref, _file_chunks(raw_dir / name))
            raw_log = raw_dir / "raw.jsonl"
            raw = raw_log.read_text(errors="replace") if raw_log.exists() else None
        grades = merged(TrialGrader(case, self.support, raw).grade(events), judged.grades)
        status, cost = _outcome(events)
        record = TrialRecord(
            id=trial_id,
            run=run.id,
            case=case.name,
            arm=arm,
            repeat=repeat,
            driver=self.driver_name,
            status=status,
            cost_usd=cost,
            passed=TrialGrader.passed(events, grades),
            harness=harness.name if harness else None,
            harness_digest=harness.digest if harness else None,
        )
        self.stores.results.add_trial(self.ws, record)
        self.stores.results.add_grades(self.ws, trial_id, grades)
        self.stores.results.add_spend(self.ws, trial_id, judged.spend)
        skills = [e.payload.skill for e in events if isinstance(e.payload, SkillActivated)]
        return TrialSummary(case.name, record, grades, skills, judged.spend)
