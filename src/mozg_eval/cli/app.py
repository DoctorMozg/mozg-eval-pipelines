"""The shared Typer app, its sub-apps and the options several commands take."""

from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from mozg_eval import __version__
from mozg_eval.drivers.agy import AgyDriver
from mozg_eval.drivers.claude import ClaudeDriver
from mozg_eval.drivers.codex import CodexDriver
from mozg_eval.drivers.opencode import OpenCodeDriver
from mozg_eval.drivers.pi import PiDriver
from mozg_eval.judge.cache import JudgeCache
from mozg_eval.judge.grading import TrialJudge
from mozg_eval.spec.models import Case

app = typer.Typer(
    name="mzeval",
    help="Run evals for a coding agent's setup, a plugin or a whole harness, on Claude Code, "
    "Codex, Pi, OpenCode and Antigravity (agy).",
    no_args_is_help=True,
)


class DriverName(StrEnum):
    claude = "claude"
    codex = "codex"
    opencode = "opencode"
    pi = "pi"
    agy = "agy"


DRIVERS: dict[
    DriverName, type[ClaudeDriver | CodexDriver | OpenCodeDriver | PiDriver | AgyDriver]
] = {
    DriverName.claude: ClaudeDriver,
    DriverName.codex: CodexDriver,
    DriverName.opencode: OpenCodeDriver,
    DriverName.pi: PiDriver,
    DriverName.agy: AgyDriver,
}

# The model family each driver's agent runs on, for the judge self-preference warning.
DRIVER_FAMILIES = {
    DriverName.claude: "anthropic",
    DriverName.codex: "openai",
    DriverName.agy: "google",
}

import_app = typer.Typer(help="Convert cases from other eval tools.", no_args_is_help=True)
app.add_typer(import_app, name="import")
harness_app = typer.Typer(
    help="Work with harnesses: instructions, skills, subagents, hooks and MCP servers an agent "
    "runs with.",
    no_args_is_help=True,
)
app.add_typer(harness_app, name="harness")
harness_import_app = typer.Typer(
    help="Make a harness from an agent's own config.", no_args_is_help=True
)
harness_app.add_typer(harness_import_app, name="import")

# `--harness none` stands for the agent's own setup, so it can be the baseline of an A/B run.
NO_HARNESS = "none"
HarnessOption = Annotated[
    list[str] | None,
    typer.Option(
        "--harness",
        help="A harness directory, or none for the agent's own setup; repeatable. Every case "
        "runs once per harness, and the first is the baseline the others are compared against.",
    ),
]

JudgeOption = Annotated[
    str | None,
    typer.Option(
        "--judge",
        help="Model for judge graders that name none, e.g. anthropic:claude-sonnet-5-5; "
        "its API key comes from the environment.",
    ),
]


def judge_cache() -> JudgeCache:
    return JudgeCache(Path.cwd() / ".mzeval" / "judge-cache")


def build_judge(cases: Sequence[Case], judge: str | None, driver: str) -> TrialJudge:
    """Builds the run's judges and warns when they share the agent's model family."""
    trial_judge = TrialJudge.for_cases(cases, judge, judge_cache())
    family = DRIVER_FAMILIES.get(DriverName(driver)) if driver in DriverName else None
    if family is not None and family in trial_judge.families():
        typer.echo(
            f"warning: a {family} judge grades a {driver} agent and may prefer its own family; "
            "pass --judge with another vendor's model for an independent grade",
            err=True,
        )
    return trial_judge


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"mzeval {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Run evals for coding-agent plugins and skills."""
