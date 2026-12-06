"""`run` and `plan`: execute cases on an agent, or estimate what that would cost."""

import asyncio
import shutil
from pathlib import Path
from typing import Annotated

import typer
from pydantic import JsonValue

from mozg_eval.cli.app import (
    DRIVERS,
    NO_HARNESS,
    DriverName,
    HarnessOption,
    JudgeOption,
    app,
    build_judge,
)
from mozg_eval.cli.shared import (
    echo_harness_comparison,
    echo_spend,
    harness_of,
    load_setups,
    push_run,
    push_target,
    setup_name,
)
from mozg_eval.drivers.protocol import AgentError
from mozg_eval.grading.compare import Comparison, arm_scores
from mozg_eval.grading.graders import EXPECT
from mozg_eval.grading.models import GradeResult
from mozg_eval.grading.routing import RoutedTrial, Routing
from mozg_eval.grading.stats import SuiteStats
from mozg_eval.grading.support import DriverSupport
from mozg_eval.judge.grading import JudgeSetupError
from mozg_eval.push import SERVER_ENV, TOKEN_ENV
from mozg_eval.report.junit import JUnitReport
from mozg_eval.runner.plan import CostHistory, Planner
from mozg_eval.runner.suite import (
    CaseFilter,
    FixtureError,
    NoCaseSelected,
    RunOptions,
    SuiteRunner,
    TrialSummary,
)
from mozg_eval.spec.loader import CASE_FILENAME, CaseLoader, CaseLoadError
from mozg_eval.storage.base import DEFAULT_WORKSPACE
from mozg_eval.storage.config import StorageConfig, open_stores


@app.command()
def run(
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True, help=f"Case files, or directories to search for {CASE_FILENAME}."
        ),
    ],
    runs: Annotated[int | None, typer.Option(min=1, help="Repeats per case.")] = None,
    model: Annotated[str | None, typer.Option(help="Model for every case.")] = None,
    threshold: Annotated[
        float, typer.Option(min=0.01, max=1.0, help="Pass rate each case needs; 1.0 is every run.")
    ] = 1.0,
    driver: Annotated[DriverName, typer.Option(help="The agent to run.")] = DriverName.claude,
    executable: Annotated[
        str | None, typer.Option(help="The agent's executable; defaults to the driver name.")
    ] = None,
    judge: JudgeOption = None,
    ablation: Annotated[
        bool,
        typer.Option(help="Also run each case without its bundle and compare the two arms."),
    ] = False,
    junit: Annotated[
        Path | None, typer.Option(help="Write a JUnit XML report here, one testcase per case.")
    ] = None,
    case: Annotated[
        list[str] | None,
        typer.Option("--case", help="Run only cases whose name matches this glob; repeatable."),
    ] = None,
    tag: Annotated[
        list[str] | None, typer.Option("--tag", help="Run only cases with this tag; repeatable.")
    ] = None,
    jobs: Annotated[
        int, typer.Option(min=1, max=16, help="Trials to run side by side; they share one login.")
    ] = 1,
    max_cost_usd: Annotated[
        float | None,
        typer.Option(
            min=0.0, help="Agent and judge spend after which no trial starts; exit 2 if reached."
        ),
    ] = None,
    push: Annotated[
        bool,
        typer.Option(
            help=f"Upload the run to ${SERVER_ENV} with ${TOKEN_ENV}; a failure is reported."
        ),
    ] = False,
    harness: HarnessOption = None,
) -> None:
    """Run and grade cases on one agent.

    Exit 0 when every case meets the threshold, 1 when one doesn't, 2 when a trial errored
    or the spend cap stopped the run, 130 when interrupted.
    With --ablation only the with-bundle arm counts toward the threshold, and with several
    --harness the baseline doesn't count. A failed --push never changes the exit code;
    `mzeval push RUN` retries it.
    """
    target = push_target() if push else None
    setups = load_setups(harness)
    files = CaseLoader.discover(paths)
    if not files:
        typer.echo(f"no {CASE_FILENAME} found under: {', '.join(map(str, paths))}", err=True)
        raise typer.Exit(2)
    wanted = executable or driver.value
    # Absolute, because each trial starts the agent from its own temp workspace.
    found = shutil.which(wanted)
    if found is None:
        typer.echo(f"agent not found: {wanted}; install it or pass --executable", err=True)
        raise typer.Exit(2)
    command = str(Path(found).absolute())
    overrides: dict[str, JsonValue] = {
        key: value for key, value in {"runs": runs, "model": model}.items() if value is not None
    }
    stores = open_stores(StorageConfig.load(Path.cwd()))
    suite = SuiteRunner(
        stores,
        DriverSupport(driver.value, DRIVERS[driver].capabilities),
        lambda home, raw_dir: DRIVERS[driver](home, raw_dir, executable=command),
        DEFAULT_WORKSPACE,
        overrides,
        lambda cases: build_judge(cases, judge, driver.value),
    )
    try:
        select = CaseFilter(tuple(case or ()), tuple(tag or ()))
        options = RunOptions(ablation, select, jobs, max_cost_usd, setups)
        result = asyncio.run(suite.run(files, options))
    except JudgeSetupError as exc:
        typer.echo(f"judge: {exc}", err=True)
        raise typer.Exit(2) from exc
    except CaseLoadError as exc:
        for issue in exc.issues:
            typer.echo(str(issue), err=True)
        raise typer.Exit(2) from exc
    except FixtureError as exc:
        typer.echo(f"fixture failed: {exc}", err=True)
        raise typer.Exit(2) from exc
    except AgentError as exc:
        typer.echo(f"agent check failed: {exc}", err=True)
        raise typer.Exit(2) from exc
    except NoCaseSelected as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except KeyboardInterrupt as exc:
        # Click would exit 1, which CI reads as a regression; 130 is the shell's SIGINT code.
        typer.echo("interrupted; trials that finished are stored", err=True)
        raise typer.Exit(130) from exc
    finally:
        stores.results.close()
    record, trials = result.run, result.trials
    names = [setup_name(setup) for setup in setups] or [NO_HARNESS]
    several = len(names) > 1
    for name, reason in sorted(result.skipped.items()):
        typer.echo(f"SKIP {name}: {reason}")
    for trial in trials:
        cost = "n/a" if trial.record.cost_usd is None else f"${trial.record.cost_usd:.4f}"
        skills = ", ".join(trial.skills) or "none"
        verdict = "PASS" if trial.record.passed else "FAIL"
        tags = [harness_of(trial.record)] if several else []
        tags += [trial.record.arm] if ablation else []
        label = f" [{', '.join(tags)}]" if tags else ""
        typer.echo(
            f"{verdict} {trial.case} #{trial.record.repeat}{label}: {trial.record.status}, "
            f"skills: {skills}, {cost}"
        )
        for grade in trial.grades:
            if grade.verdict == "fail":
                typer.echo(f"    {grade.name}: {grade.detail}")
    grades = grades_of(trials)
    if ablation:
        for name in names:
            mine = [t.record for t in trials if harness_of(t.record) == name]
            with_arm, without_arm = (
                arm_scores([r for r in mine if r.arm == arm], grades, True)
                for arm in ("with", "without")
            )
            if several:
                typer.echo(f"harness {name}:")
            for line in Comparison.of(with_arm, without_arm).summary("with", "without"):
                typer.echo(line)
    with_bundle = [t for t in trials if t.record.arm == "with"]
    if several:
        echo_harness_comparison([t.record for t in with_bundle], grades, names)
    # The baseline harness is a reference point, like the without arm, so it gates nothing.
    gated_trials = [t for t in with_bundle if not several or harness_of(t.record) != names[0]]
    _echo_routing(files, gated_trials)
    echo_spend(trials, agents=True)
    gated = [t.record for t in gated_trials]
    if junit is not None:
        report = JUnitReport(f"mzeval.{driver.value}", threshold)
        junit.parent.mkdir(parents=True, exist_ok=True)
        junit.write_text(report.build(gated, grades_of(trials), result.skipped), encoding="utf-8")
    stats = SuiteStats.of(gated, threshold)
    rate, low, high = stats.pass_rate()
    typer.echo(
        f"run {record.id}: {len(trials)} trials, {len(stats.cases)} cases, "
        f"{rate:.0%} at or above {threshold:.0%} (95% CI {low:.0%}-{high:.0%})"
    )
    if target is not None and not push_run(target, record.id):
        typer.echo(f"retry with: mzeval push {record.id}", err=True)
    if result.capped:
        typer.echo(
            f"spend cap ${max_cost_usd} reached: {result.not_started} trials not started", err=True
        )
        raise typer.Exit(2)
    if any(trial.record.status in ("error", "timeout") for trial in trials):
        raise typer.Exit(2)
    if stats.failing():
        typer.echo("below threshold: " + ", ".join(c.case for c in stats.failing()))
        raise typer.Exit(1)


def grades_of(trials: list[TrialSummary]) -> dict[str, list[GradeResult]]:
    return {t.record.id: t.grades for t in trials}


def _echo_routing(files: list[Path], trials: list[TrialSummary]) -> None:
    """Only trials whose driver could report skills count, so silence isn't read as a miss."""
    cases = {case.name: case for case in map(CaseLoader().load, files)}
    routed = [
        RoutedTrial.of(cases[t.case], t.skills)
        for t in trials
        if any(g.name == EXPECT and g.verdict != "n/a" for g in t.grades)
    ]
    labelled = [r for r in routed if r is not None]
    if labelled:
        typer.echo(f"routing over {len(labelled)} trials:")
        for line in Routing.of(labelled).summary():
            typer.echo(f"  {line}")


@app.command()
def plan(
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True, help=f"Case files, or directories to search for {CASE_FILENAME}."
        ),
    ],
    runs: Annotated[int | None, typer.Option(min=1, help="Repeats per case.")] = None,
    driver: Annotated[DriverName, typer.Option(help="The agent to plan for.")] = DriverName.claude,
    ablation: Annotated[
        bool, typer.Option(help="Plan the without-bundle arm too, as run --ablation would.")
    ] = False,
    harness: HarnessOption = None,
) -> None:
    """Validate cases and estimate a run's cost from stored runs; no agent starts."""
    setups = load_setups(harness)
    support = DriverSupport(driver.value, DRIVERS[driver].capabilities)
    for setup in filter(None, setups):
        if gap := support.harness_gap(setup):
            typer.echo(gap, err=True)
            raise typer.Exit(2)
    files = CaseLoader.discover(paths)
    if not files:
        typer.echo(f"no {CASE_FILENAME} found under: {', '.join(map(str, paths))}", err=True)
        raise typer.Exit(2)
    loader = CaseLoader()
    try:
        cases = [loader.load(path) for path in files]
    except CaseLoadError as exc:
        for issue in exc.issues:
            typer.echo(str(issue), err=True)
        raise typer.Exit(2) from exc
    stores = open_stores(StorageConfig.load(Path.cwd()))
    try:
        history = CostHistory.load(stores.results, DEFAULT_WORKSPACE, driver.value)
    finally:
        stores.results.close()
    planner = Planner(support, history)
    for line in Planner.summary(planner.estimate(cases, runs, ablation, len(setups))):
        typer.echo(line)
