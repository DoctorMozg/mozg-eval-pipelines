"""`rejudge` and `pairwise`: judge stored runs again without running any agent."""

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mozg_eval.cli.app import JudgeOption, app, build_judge, judge_cache
from mozg_eval.cli.shared import echo_spend, load_run, run_groups, total
from mozg_eval.judge.grading import JudgeSetupError, TrialJudge
from mozg_eval.runner.pairwise import PairwiseJudger
from mozg_eval.runner.rejudge import Rejudger
from mozg_eval.spec.loader import CASE_FILENAME, CaseLoader, CaseLoadError
from mozg_eval.storage.base import DEFAULT_WORKSPACE
from mozg_eval.storage.config import StorageConfig, open_stores


@app.command()
def rejudge(
    run_id: Annotated[str, typer.Argument(help="The stored run to regrade.")],
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True, help=f"The run's case files, or directories of {CASE_FILENAME}."
        ),
    ],
    judge: JudgeOption = None,
) -> None:
    """Regrade a stored run's judge graders from its stored events, without running any agent."""
    loader = CaseLoader()
    try:
        cases = {c.name: c for c in map(loader.load, CaseLoader.discover(paths))}
        trial_judge = TrialJudge.for_cases(cases.values(), judge, judge_cache())
    except CaseLoadError as exc:
        for issue in exc.issues:
            typer.echo(str(issue), err=True)
        raise typer.Exit(2) from exc
    except JudgeSetupError as exc:
        typer.echo(f"judge: {exc}", err=True)
        raise typer.Exit(2) from exc
    stores = open_stores(StorageConfig.load(Path.cwd()))
    try:
        trials = asyncio.run(
            Rejudger(stores, DEFAULT_WORKSPACE, trial_judge).rejudge(run_id, cases)
        )
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    finally:
        stores.results.close()
    for trial in trials:
        verdict = "PASS" if trial.record.passed else "FAIL"
        typer.echo(f"{verdict} {trial.case} #{trial.record.repeat}")
        judged = {n for g in cases[trial.case].graders if g.type == "judge" for n in g.items()}
        for grade in trial.grades:
            if grade.name in judged:
                typer.echo(f"    {grade.name}: {grade.verdict}, {grade.detail}")
    echo_spend(trials, agents=False)
    typer.echo(f"run {run_id}: rejudged {len(trials)} trials")


@app.command()
def pairwise(
    run_id: Annotated[str, typer.Argument(help="The stored run to judge head to head.")],
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True, help=f"The run's case files, or directories of {CASE_FILENAME}."
        ),
    ],
    harness: Annotated[
        list[str] | None,
        typer.Option("--harness", help="Two harnesses of the run, baseline first."),
    ] = None,
    judge: JudgeOption = None,
) -> None:
    """Judge a run's two arms or harnesses head to head on each judge criterion, in both orders."""
    trials, _ = load_run(run_id)
    groups, _ = run_groups(run_id, trials, harness)
    if len(groups) != 2:
        typer.echo(
            f"pairwise needs two groups; run {run_id} holds {', '.join(groups)}. "
            "Run with --ablation, or name two harnesses with --harness",
            err=True,
        )
        raise typer.Exit(2)
    (control, untreated), (treatment, treated) = groups.items()
    try:
        cases = {c.name: c for c in map(CaseLoader().load, CaseLoader.discover(paths))}
        driver = trials[0].driver
        trial_judge = build_judge(list(cases.values()), judge, driver)
    except CaseLoadError as exc:
        for issue in exc.issues:
            typer.echo(str(issue), err=True)
        raise typer.Exit(2) from exc
    except JudgeSetupError as exc:
        typer.echo(f"judge: {exc}", err=True)
        raise typer.Exit(2) from exc
    stores = open_stores(StorageConfig.load(Path.cwd()))
    try:
        judger = PairwiseJudger(stores, DEFAULT_WORKSPACE, trial_judge)
        result = asyncio.run(judger.compare(run_id, cases, treated, untreated))
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    finally:
        stores.results.close()
    for line in result.lines(treatment, control):
        typer.echo(line)
    if costs := [s.cost_usd for s in result.spend]:
        typer.echo("spend: judges " + total(costs, "calls"))
