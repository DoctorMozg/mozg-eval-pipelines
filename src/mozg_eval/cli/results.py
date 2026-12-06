"""`compare`, `scorecard`, `report` and `push`: read stored runs back."""

from pathlib import Path
from typing import Annotated

import typer

from mozg_eval.cli.app import app
from mozg_eval.cli.shared import (
    echo_harness_comparison,
    harness_of,
    load_run,
    push_run,
    push_target,
    run_groups,
)
from mozg_eval.grading.compare import Comparison, arm_scores
from mozg_eval.grading.scorecard import Scorecard
from mozg_eval.report.html import ReportBuilder
from mozg_eval.storage.base import DEFAULT_WORKSPACE
from mozg_eval.storage.config import StorageConfig, open_stores


@app.command()
def compare(
    run_id: Annotated[str, typer.Argument(help="The stored run to compare.")],
    baseline: Annotated[
        str | None,
        typer.Argument(help="A second stored run to compare against; default: the run's own arms."),
    ] = None,
    harness: Annotated[
        list[str] | None,
        typer.Option(
            "--harness",
            help="Two harnesses of the run, baseline first, to compare with each other.",
        ),
    ] = None,
) -> None:
    """Compare scores per case: a run's arms or harnesses, or a run against a baseline run."""
    if harness and baseline:
        typer.echo("--harness compares within one run; leave out the baseline run", err=True)
        raise typer.Exit(2)
    loaded = {rid: load_run(rid) for rid in filter(None, (run_id, baseline))}
    trials, grades = loaded[run_id]
    names = sorted({harness_of(t) for t in trials})
    if baseline is None and (harness or len(names) > 1):
        if len(harness or []) != 2 or not set(harness or []) <= set(names):
            typer.echo(
                f"run {run_id} holds harnesses {', '.join(names)}; "
                "name two with --harness BASELINE --harness OTHER",
                err=True,
            )
            raise typer.Exit(2)
        assert harness is not None
        with_trials = [t for t in trials if t.arm == "with"]
        echo_harness_comparison(with_trials, grades, harness)
        return
    if baseline is None:
        with_arm = arm_scores([t for t in trials if t.arm == "with"], grades, True)
        without_arm = arm_scores([t for t in trials if t.arm == "without"], grades, True)
        lines = Comparison.of(with_arm, without_arm).summary("with", "without")
    else:
        base_trials, base_grades = loaded[baseline]
        current = arm_scores([t for t in trials if t.arm == "with"], grades, False)
        previous = arm_scores([t for t in base_trials if t.arm == "with"], base_grades, False)
        lines = Comparison.of(current, previous).summary(run_id[-8:], baseline[-8:])
    for line in lines:
        typer.echo(line)


@app.command()
def scorecard(
    run_id: Annotated[str, typer.Argument(help="The stored run to score.")],
    harness: Annotated[
        list[str] | None,
        typer.Option("--harness", help="Harnesses of the run to set side by side, baseline first."),
    ] = None,
) -> None:
    """Per-criterion results of a run: mean credit and passes per arm or harness, with deltas."""
    trials, grades = load_run(run_id)
    groups, ablation = run_groups(run_id, trials, harness)
    for line in Scorecard.of(groups, grades, ablation).lines():
        typer.echo(line)


@app.command("push")
def push_command(
    run_id: Annotated[str, typer.Argument(help="The stored run to upload.")],
) -> None:
    """Upload a stored run to $MZEVAL_SERVER with $MZEVAL_TOKEN; resending a run is safe."""
    if not push_run(push_target(), run_id):
        raise typer.Exit(2)


@app.command()
def report(
    run_id: Annotated[
        str | None, typer.Option("--run", help="Run id (default: the latest stored run).")
    ] = None,
    out: Annotated[Path, typer.Option(help="Where to write the HTML.")] = Path("report.html"),
    threshold: Annotated[
        float, typer.Option(min=0.01, max=1.0, help="Pass rate each case needs; 1.0 is every run.")
    ] = 1.0,
) -> None:
    """Write a static HTML report of a stored run, with the trend across stored runs."""
    stores = open_stores(StorageConfig.load(Path.cwd()))
    try:
        html = ReportBuilder(stores.results, DEFAULT_WORKSPACE, threshold).build(run_id)
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    finally:
        stores.results.close()
    out.write_text(html, encoding="utf-8")
    typer.echo(f"wrote {out}")
