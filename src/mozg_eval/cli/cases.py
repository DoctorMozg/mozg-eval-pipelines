"""`lint`, `schema` and the importers: work with case files and harnesses."""

import json
import os
from pathlib import Path
from typing import Annotated

import typer

from mozg_eval.cli.app import app, harness_import_app, import_app
from mozg_eval.importers.claude_harness import ClaudeHarnessImporter, ClaudePart
from mozg_eval.importers.claude_plugin_eval import ClaudePluginEvalImporter, render_report
from mozg_eval.spec.harness import (
    HARNESS_FILENAME,
    HarnessLoader,
    HarnessLoadError,
    HarnessManifest,
)
from mozg_eval.spec.lint import CaseLinter
from mozg_eval.spec.loader import CASE_FILENAME, CaseLoader, CaseLoadError
from mozg_eval.spec.models import Case


@app.command()
def lint(
    paths: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            help=f"Case files, or folders to search for {CASE_FILENAME} and {HARNESS_FILENAME}.",
        ),
    ],
) -> None:
    """Validate case files and harnesses; exit 1 if any is invalid."""
    cases = CaseLoader()
    harnesses = HarnessLoader()
    case_files = cases.discover([p for p in paths if p.name != HARNESS_FILENAME])
    harness_dirs = harnesses.discover(paths)
    if not case_files and not harness_dirs:
        found = f"no {CASE_FILENAME} or {HARNESS_FILENAME} found under"
        typer.echo(f"{found}: {', '.join(map(str, paths))}", err=True)
        raise typer.Exit(2)

    invalid = 0
    for path in case_files:
        try:
            case = cases.load(path)
        except CaseLoadError as exc:
            invalid += 1
            for issue in exc.issues:
                typer.echo(str(issue), err=True)
            continue
        for issue in CaseLinter().warnings(path, case):
            typer.echo(f"warning: {issue}", err=True)
    bad_harnesses = 0
    for root in harness_dirs:
        try:
            harnesses.load(root)
        except HarnessLoadError as exc:
            bad_harnesses += 1
            for issue in exc.issues:
                typer.echo(str(issue), err=True)
    if case_files:
        typer.echo(f"{len(case_files) - invalid} of {len(case_files)} case files valid")
    if harness_dirs:
        typer.echo(f"{len(harness_dirs) - bad_harnesses} of {len(harness_dirs)} harnesses valid")
    if invalid or bad_harnesses:
        raise typer.Exit(1)


@app.command()
def schema(
    harness: Annotated[
        bool, typer.Option("--harness", help=f"Print the schema of {HARNESS_FILENAME} instead.")
    ] = False,
) -> None:
    """Print the JSON Schema of the case format, for editors and other tools."""
    model = HarnessManifest if harness else Case
    typer.echo(json.dumps(model.model_json_schema(by_alias=True), indent=2))


@import_app.command("claude-plugin-eval")
def import_claude_plugin_eval(
    roots: Annotated[
        list[Path],
        typer.Argument(
            exists=True, file_okay=False, help="Directories holding 1.1 case.yaml files."
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(help="Write cases under this directory instead of next to the originals."),
    ] = None,
    report: Annotated[
        Path | None,
        typer.Option(help="Report path (default: migration-report.md in --out or here)."),
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite existing v2 case files.")] = False,
) -> None:
    """Convert claude plugin eval 1.1 cases to mzeval/2; the originals are left in place."""
    summary = ClaudePluginEvalImporter().import_tree(roots, out, force=force)
    report_path = report or (out or Path.cwd()) / "migration-report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(summary), encoding="utf-8")
    typer.echo(
        f"{len(summary.written)} cases written, {len(summary.existing)} skipped (already exist), "
        f"{len(summary.flags)} graders flagged; report: {report_path}"
    )
    for error in summary.errors:
        typer.echo(error, err=True)
    if summary.errors:
        typer.echo(f"{len(summary.errors)} problems; those cases were not converted", err=True)
        raise typer.Exit(1)


@harness_import_app.command("claude")
def import_claude_harness(
    dest: Annotated[Path, typer.Argument(help="New or empty directory for the harness.")],
    name: Annotated[
        str | None, typer.Option(help="Harness name; defaults to the directory name.")
    ] = None,
    source: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            file_okay=False,
            help="Claude config dir; default $CLAUDE_CONFIG_DIR or ~/.claude.",
        ),
    ] = None,
    part: Annotated[
        list[ClaudePart] | None,
        typer.Option("--part", help="Copy only this part; repeatable. Default: all of them."),
    ] = None,
) -> None:
    """Copy CLAUDE.md, rules, skills, agents and hooks into a harness.

    Logins, history, projects/, .claude.json and settings other than hooks are never copied;
    MCP servers and plugins go into harness.mzeval.yaml by hand.
    """
    config = source or Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    importer = ClaudeHarnessImporter(config, Path.home())
    try:
        summary = importer.run(dest, name or dest.name, part or list(ClaudePart))
    except FileExistsError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except HarnessLoadError as exc:
        for issue in exc.issues:
            typer.echo(str(issue), err=True)
        raise typer.Exit(2) from exc
    for warning in summary.warnings:
        typer.echo(f"warning: {warning}", err=True)
    copied = ", ".join(f"{count} {kind}" for kind, count in summary.copied.items())
    typer.echo(f"harness {name or dest.name} at {dest}: {copied}")
    typer.echo("MCP servers and plugins aren't imported; add them to " + HARNESS_FILENAME)
