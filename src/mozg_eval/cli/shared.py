"""Helpers several commands share: harness setups, stored runs, push and spend."""

import asyncio
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import typer

from mozg_eval.cli.app import NO_HARNESS
from mozg_eval.grading.compare import Comparison, arm_scores
from mozg_eval.grading.models import GradeResult
from mozg_eval.push import PushError, PushTarget, RunPusher
from mozg_eval.runner.suite import TrialSummary
from mozg_eval.spec.harness import Harness, HarnessLoader, HarnessLoadError
from mozg_eval.storage.base import DEFAULT_WORKSPACE, TrialRecord
from mozg_eval.storage.config import StorageConfig, open_stores


def push_target() -> PushTarget:
    try:
        return PushTarget.from_env(os.environ)
    except PushError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc


def push_run(target: PushTarget, run_id: str) -> bool:
    """Push a stored run; a failure is reported and returned, so callers pick the exit code."""
    stores = open_stores(StorageConfig.load(Path.cwd()))

    async def push() -> int:
        async with target.client() as client:
            return await RunPusher(stores, DEFAULT_WORKSPACE, client).push(run_id)

    try:
        count = asyncio.run(push())
    except (PushError, LookupError) as exc:
        typer.echo(f"push failed: {exc}", err=True)
        return False
    finally:
        stores.results.close()
    typer.echo(f"pushed run {run_id}: {count} trials to {target.server}")
    return True


def setup_name(setup: Harness | None) -> str:
    return NO_HARNESS if setup is None else setup.name


def harness_of(trial: TrialRecord) -> str:
    return trial.harness or NO_HARNESS


def load_setups(values: list[str] | None) -> tuple[Harness | None, ...]:
    """The --harness values loaded in order; a broken harness or a repeated name exits 2."""
    loader = HarnessLoader()
    setups: list[Harness | None] = []
    for value in values or ():
        if value == NO_HARNESS:
            setups.append(None)
            continue
        try:
            setups.append(loader.load(Path(value)))
        except HarnessLoadError as exc:
            for issue in exc.issues:
                typer.echo(str(issue), err=True)
            raise typer.Exit(2) from exc
    names = [setup_name(setup) for setup in setups]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        typer.echo(f"--harness names a harness twice: {', '.join(repeated)}", err=True)
        raise typer.Exit(2)
    return tuple(setups)


def echo_harness_comparison(
    trials: list[TrialRecord], grades: Mapping[str, Sequence[GradeResult]], names: list[str]
) -> None:
    """Each harness against the first, case by case, on the with-bundle arm."""
    scores = {
        name: arm_scores([t for t in trials if harness_of(t) == name], grades, False)
        for name in names
    }
    for name in names[1:]:
        for line in Comparison.of(scores[name], scores[names[0]]).summary(name, names[0]):
            typer.echo(line)


def total(costs: list[float | None], what: str) -> str:
    """An unknown price is reported as such, never added in as $0."""
    known = [c for c in costs if c is not None]
    text = f"${sum(known):.4f} over {len(costs)} {what}"
    if unpriced := len(costs) - len(known):
        text += f", {unpriced} unpriced"
    return text


type StoredRun = tuple[list[TrialRecord], dict[str, list[GradeResult]]]


def load_run(run_id: str) -> StoredRun:
    """A stored run's trials and grades; an unknown run exits 2."""
    stores = open_stores(StorageConfig.load(Path.cwd()))
    try:
        if stores.results.get_run(DEFAULT_WORKSPACE, run_id) is None:
            typer.echo(f"no stored run {run_id!r}", err=True)
            raise typer.Exit(2)
        return (
            stores.results.list_trials(DEFAULT_WORKSPACE, run_id),
            stores.results.list_grades(DEFAULT_WORKSPACE, run_id),
        )
    finally:
        stores.results.close()


def run_groups(
    run_id: str, trials: list[TrialRecord], harness: list[str] | None
) -> tuple[dict[str, list[TrialRecord]], bool]:
    """The groups to set side by side, baseline first, and whether they are ablation arms."""
    names = sorted({harness_of(t) for t in trials})
    if harness or len(names) > 1:
        if len(harness or []) < 2 or not set(harness or []) <= set(names):
            typer.echo(
                f"run {run_id} holds harnesses {', '.join(names)}; "
                "name two or more with --harness BASELINE --harness OTHER",
                err=True,
            )
            raise typer.Exit(2)
        assert harness is not None
        with_arm = [t for t in trials if t.arm == "with"]
        return {h: [t for t in with_arm if harness_of(t) == h] for h in harness}, False
    arms = {arm: [t for t in trials if t.arm == arm] for arm in ("without", "with")}
    if not arms["without"]:
        return {"with": arms["with"]}, False
    return arms, True


def echo_spend(trials: list[TrialSummary], agents: bool) -> None:
    parts = [total([t.record.cost_usd for t in trials], "trials")] if agents else []
    judge_costs = [s.cost_usd for t in trials for s in t.judge_spend]
    if judge_costs:
        parts.append("judges " + total(judge_costs, "calls"))
    if parts:
        typer.echo("spend: " + "; ".join(parts))
