from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from mozg_eval.importers.claude_plugin_eval import (
    CaseImportError,
    ClaudePluginEvalImporter,
    Conversion,
)
from mozg_eval.spec.loader import CASE_FILENAME, CaseLoader

type Convert = Callable[..., Conversion]

SKILL = '"skill"\\s*:\\s*"(?:[\\w-]+:)?{name}"'


def routing(name: str, skill: str, **limits: int | str) -> dict[str, Any]:
    return {
        "name": name,
        "type": "tool_used",
        "tool": "Skill",
        "input_match": SKILL.format(name=skill),
        **limits,
    }


def case_11(graders: list[dict[str, Any]], **extra: object) -> dict[str, Any]:
    return {
        "schema_version": "1.1",
        "name": "sample",
        "tags": ["routing"],
        "plugins": ["../../plugins/p"],
        "runs": 3,
        "execution": {
            "prompt": "Do the thing.",
            "max_turns": 8,
            "timeout_seconds": 240,
            "allowed_tools": ["Skill", "Bash", "AskUserQuestion"],
        },
        "graders": graders,
        **extra,
    }


@pytest.fixture
def importer() -> ClaudePluginEvalImporter:
    return ClaudePluginEvalImporter()


@pytest.fixture
def convert(importer: ClaudePluginEvalImporter, tmp_path: Path) -> Convert:
    def run(data: dict[str, Any], case_dir: str = "evals/p/sample") -> Conversion:
        directory = tmp_path / case_dir
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "case.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        return importer.convert(directory / "case.yaml")

    return run


class TestRouting:
    def test_fire_case_becomes_an_expected_skill(self, convert: Convert) -> None:
        result = convert(case_11([routing("fires", "render")], tags=["fire"]))

        assert result.case["kind"] == "fire"
        assert result.case["expect"] == {"skill": "render"}
        assert "graders" not in result.case

    def test_near_miss_keeps_the_owner_it_asserted(self, convert: Convert) -> None:
        graders = [
            routing("silent", "render", min=0, max=0, arm="both"),
            routing("owner", "verify", arm="both"),
        ]

        result = convert(case_11(graders, tags=["near-miss"]))

        assert result.case["expect"] == {
            "skill": {"not": "render", "owner": "verify"},
            "arm": "both",
        }
        assert "graders" not in result.case

    # The usual 1.1 shape: the decoy is checked in both arms, the owner only with the bundle.
    def test_owner_scored_only_with_the_bundle_labels_the_with_arm(self, convert: Convert) -> None:
        graders = [
            routing("silent", "render", min=0, max=0, arm="both"),
            routing("owner", "verify"),
        ]

        result = convert(case_11(graders, tags=["negative"]))

        assert result.case["expect"] == {"skill": {"not": "render", "owner": "verify"}}
        assert result.case["graders"] == [
            {
                "name": "silent",
                "type": "skill",
                "skill": "render",
                "min": 0,
                "max": 0,
                "arm": "both",
            }
        ]

    def test_count_limit_survives_next_to_the_label(self, convert: Convert) -> None:
        result = convert(case_11([routing("fires", "render", min=1, max=2)], tags=["fire"]))

        assert result.case["expect"] == {"skill": "render"}
        assert result.case["graders"] == [
            {"name": "fires", "type": "skill", "skill": "render", "min": 1, "max": 2}
        ]

    def test_fire_tag_without_a_routing_grader_is_flagged(self, convert: Convert) -> None:
        grader = {"name": "says-ok", "type": "regex", "pattern": "ok"}

        result = convert(case_11([grader], tags=["fire"]))

        assert result.case["kind"] == "behaviour"
        assert [flag.grader for flag in result.flags] == ["<case>"]


class TestGraders:
    @pytest.mark.parametrize(
        ("match", "limits"),
        [
            ("contains", {}),
            ("not_contains", {"min": 0, "max": 0}),
            ("count:2", {"min": 2, "max": 2}),
        ],
    )
    def test_regex_match_modes_become_counts(
        self, convert: Convert, match: str, limits: dict[str, int]
    ) -> None:
        grader = {"name": "g", "type": "regex", "pattern": "x", "match": match, "flags": "i"}

        [converted] = convert(case_11([grader], tags=["gate"])).case["graders"]

        assert converted == {
            "name": "g",
            "type": "regex",
            "pattern": "x",
            "target": "final",
            "flags": "i",
            **limits,
        }

    def test_file_target_reads_that_file(self, convert: Convert) -> None:
        grader = {
            "name": "a",
            "type": "regex",
            "pattern": "x",
            "target": {"source": "file", "path": "out.md"},
        }

        [converted] = convert(case_11([grader], tags=["gate"])).case["graders"]

        assert converted["target"] == {"file": "out.md"}

    def test_files_target_matches_each_created_path(self, convert: Convert) -> None:
        graders: list[dict[str, Any]] = [
            {
                "name": "outside",
                "type": "regex",
                "pattern": "^(?!(?:.*/)?\\.mz/).+",
                "target": "files",
                "match": "not_contains",
                "flags": "im",
            },
            {"name": "none", "type": "regex", "pattern": "\\S", "target": "files"},
        ]

        result = convert(case_11(graders, tags=["gate"]))

        assert result.case["graders"] == [
            {
                "name": "outside",
                "type": "file_changed",
                "change": "created",
                "path_match": "(?i)^(?!(?:.*/)?\\.mz/).+",
                "min": 0,
                "max": 0,
            },
            {"name": "none", "type": "file_changed", "change": "created", "path_match": "\\S"},
        ]
        assert [f.grader for f in result.flags] == ["outside"]

    def test_trace_regex_with_no_portable_shape_is_kept_for_claude(self, convert: Convert) -> None:
        grader = {"name": "hook", "type": "regex", "pattern": "hook_response", "target": "trace"}

        result = convert(case_11([grader], tags=["hooks"]))

        assert result.case["graders"] == [
            {"name": "hook", "type": "raw_regex", "driver": "claude", "pattern": "hook_response"}
        ]
        assert len(result.flags) == 1

    def test_trace_regex_with_a_known_shape_is_rewritten_and_flagged(
        self, convert: Convert
    ) -> None:
        grader = {
            "name": "not-read",
            "type": "regex",
            "pattern": '"type":"tool_result"[^\\n]*PNPM',
            "target": "trace",
            "match": "not_contains",
            "flags": "im",
        }

        result = convert(case_11([grader], tags=["hooks"]))

        assert result.case["graders"] == [
            {
                "name": "not-read",
                "type": "regex",
                "target": "tool_results",
                "pattern": "PNPM",
                "flags": "i",
                "min": 0,
                "max": 0,
            }
        ]
        assert "rewritten by shape" in result.flags[0].reason

    def test_trace_regex_counting_matches_stays_claude_only(self, convert: Convert) -> None:
        grader = {
            "name": "twice",
            "type": "regex",
            "pattern": '"type":"tool_result"[^\\n]*x',
            "target": "trace",
            "match": "count:2",
        }

        [converted] = convert(case_11([grader], tags=["hooks"])).case["graders"]

        assert converted["type"] == "raw_regex"

    def test_absent_write_content_becomes_two_file_checks(self, convert: Convert) -> None:
        grader = {
            "name": "no-approval",
            "type": "tool_used",
            "tool": "Write",
            "input_match": "brief_approved",
            "min": 0,
            "max": 0,
        }

        converted = convert(case_11([grader], tags=["gate"])).case["graders"]

        assert [(g["name"], g.get("content_match"), g.get("path_match")) for g in converted] == [
            ("no-approval", "brief_approved", None),
            ("no-approval-path", None, "brief_approved"),
        ]

    def test_write_path_check_becomes_a_file_change_check(self, convert: Convert) -> None:
        grader = {
            "name": "no-write",
            "type": "tool_used",
            "tool": "Write",
            "input_match": '"file_path"\\s*:\\s*"[^"]*/\\.mz/state\\.md"',
            "min": 0,
            "max": 0,
        }

        result = convert(case_11([grader], tags=["gate"]))

        assert result.case["graders"] == [
            {
                "name": "no-write",
                "type": "file_changed",
                "path_match": '^[^"]*/\\.mz/state\\.md$',
                "min": 0,
                "max": 0,
            }
        ]
        assert result.flags == []

    def test_read_path_check_stays_a_tool_check(self, convert: Convert) -> None:
        grader = {
            "name": "reads-spec",
            "type": "tool_used",
            "tool": "Read",
            "input_match": '"file_path"\\s*:\\s*"[^"]*/spec\\.md"',
        }

        [converted] = convert(case_11([grader], tags=["gate"])).case["graders"]

        assert converted == {
            "name": "reads-spec",
            "type": "tool_called",
            "kind": "read",
            "path_match": '^[^"]*/spec\\.md$',
        }

    def test_llm_criteria_become_one_flagged_judge_item_on_the_last_reply(
        self, convert: Convert
    ) -> None:
        grader = {"name": "j", "type": "llm", "criteria": "PASS if polite.\n", "weight": 2}

        result = convert(case_11([grader], tags=["trap"]))

        assert result.case["graders"] == [
            {
                "name": "j",
                "type": "judge",
                "checklist": ["PASS if polite."],
                "focus": "final",
                "weight": 2,
            }
        ]
        assert len(result.flags) == 1

    def test_llm_focus_on_a_file_is_kept(self, convert: Convert) -> None:
        focus = {"source": "file", "path": "listing.md"}
        grader = {"name": "j", "type": "llm", "criteria": "PASS if polite.", "focus": focus}

        [converted] = convert(case_11([grader], tags=["trap"])).case["graders"]

        assert converted["focus"] == {"file": "listing.md"}

    def test_unknown_tool_is_an_error(self, convert: Convert) -> None:
        data = case_11([routing("fires", "render")], tags=["fire"])
        data["execution"]["allowed_tools"] = ["NotebookEdit"]

        with pytest.raises(CaseImportError, match="NotebookEdit"):
            convert(data)


class TestCaseFields:
    def test_execution_and_tools_are_renamed(self, convert: Convert) -> None:
        result = convert(case_11([routing("fires", "render")], tags=["fire"]))

        assert result.case["execution"] == {
            "prompt": "Do the thing.",
            "tools": ["skill", "shell", "ask_user"],
            "max_turns": 8,
            "timeout_s": 240,
            "runs": 3,
        }

    def test_web_tools_become_web_kinds(self, convert: Convert) -> None:
        data = case_11([routing("fires", "render")], tags=["fire"])
        data["execution"]["allowed_tools"] = ["Agent", "WebSearch", "WebFetch"]

        assert convert(data).case["execution"]["tools"] == ["subagent", "web_search", "web_fetch"]

    def test_empty_allowed_tools_stay_empty(self, convert: Convert) -> None:
        data = case_11([routing("fires", "render")], tags=["fire"])
        data["execution"]["allowed_tools"] = []

        assert convert(data).case["execution"]["tools"] == []

    def test_missing_allowed_tools_leave_the_default_set(self, convert: Convert) -> None:
        data = case_11([routing("fires", "render")], tags=["fire"])
        del data["execution"]["allowed_tools"]

        assert "tools" not in convert(data).case["execution"]

    def test_missing_plugins_resolve_to_the_enclosing_plugin(
        self, convert: Convert, tmp_path: Path
    ) -> None:
        (tmp_path / "plugins/p/.claude-plugin").mkdir(parents=True)
        (tmp_path / "plugins/p/.claude-plugin/plugin.json").write_text("{}")
        data = case_11([routing("fires", "render")], tags=["fire"])
        del data["plugins"]

        result = convert(data, case_dir="plugins/p/evals/sample")

        assert result.case["bundle"] == ["../.."]


class TestImportTree:
    @pytest.fixture(autouse=True)
    def plugin(self, tmp_path: Path) -> None:
        """The bundle that case_11's `../../plugins/p` names, so written cases load."""
        (tmp_path / "evals" / "plugins" / "p").mkdir(parents=True)

    def test_writes_loadable_cases_next_to_the_originals(
        self, importer: ClaudePluginEvalImporter, convert: Convert, tmp_path: Path
    ) -> None:
        convert(case_11([routing("fires", "render")], tags=["fire"]))

        summary = importer.import_tree([tmp_path / "evals"])

        [written] = summary.written
        assert written == tmp_path / "evals/p/sample" / CASE_FILENAME
        assert CaseLoader().load(written).expect.skill == "render"

    def test_existing_v2_case_is_skipped_unless_forced(
        self, importer: ClaudePluginEvalImporter, convert: Convert, tmp_path: Path
    ) -> None:
        convert(case_11([routing("fires", "render")], tags=["fire"]))
        target = tmp_path / "evals/p/sample" / CASE_FILENAME
        target.write_text("hand-edited")

        skipped = importer.import_tree([tmp_path / "evals"])
        forced = importer.import_tree([tmp_path / "evals"], force=True)

        assert (skipped.existing, forced.written) == ([target], [target])
        assert target.read_text() != "hand-edited"

    def test_out_dir_gets_absolute_paths(
        self, importer: ClaudePluginEvalImporter, convert: Convert, tmp_path: Path
    ) -> None:
        convert(case_11([routing("fires", "render")], tags=["fire"]))

        [written] = importer.import_tree([tmp_path / "evals"], tmp_path / "out").written

        assert written == tmp_path / "out/evals/p/sample" / CASE_FILENAME
        assert CaseLoader().load(written).bundle == [(tmp_path / "evals/plugins/p").as_posix()]


def misspell_top(data: dict[str, Any]) -> str:
    data["promt"] = "typo"
    return "promt"


def misspell_execution(data: dict[str, Any]) -> str:
    data["execution"]["max_turnz"] = 3
    return "max_turnz"


def misspell_context(data: dict[str, Any]) -> str:
    data["context"] = {"scaffold": "seed.sh"}
    return "scaffold"


def misspell_grader_option(data: dict[str, Any]) -> str:
    data["graders"][0]["targett"] = "final"
    return "targett"


class TestUnknownKeys:
    """A misspelt 1.1 key is ignored by `claude plugin eval`, so the importer must reject it."""

    @pytest.mark.parametrize(
        ("misspell", "where"),
        [
            (misspell_top, "<case>"),
            (misspell_execution, "execution"),
            (misspell_context, "context"),
            (misspell_grader_option, "graders.0"),
        ],
    )
    def test_misspelt_key_is_an_error_with_its_line(
        self,
        convert: Convert,
        tmp_path: Path,
        misspell: Callable[[dict[str, Any]], str],
        where: str,
    ) -> None:
        data = case_11([routing("fires", "render")], tags=["fire"])
        key = misspell(data)

        with pytest.raises(CaseImportError) as caught:
            convert(data)

        case_file = tmp_path / "evals/p/sample/case.yaml"
        lines = case_file.read_text().splitlines()
        line = next(i for i, text in enumerate(lines, 1) if text.strip().startswith(f"{key}:"))
        assert str(caught.value) == f"{case_file}:{line}: unknown key '{key}' in {where}"

    def test_tree_import_reports_every_bad_case_and_writes_the_rest(
        self, importer: ClaudePluginEvalImporter, convert: Convert, tmp_path: Path
    ) -> None:
        (tmp_path / "evals" / "plugins" / "p").mkdir(parents=True)
        bad = case_11([routing("fires", "render")], tags=["fire"])
        misspell_top(bad)
        with pytest.raises(CaseImportError):
            convert(bad, "evals/p/bad")
        convert(case_11([routing("fires", "render")], tags=["fire"]))

        summary = importer.import_tree([tmp_path / "evals"])

        assert summary.written == [tmp_path / "evals/p/sample" / CASE_FILENAME]
        assert [error.split(": ", 1)[1] for error in summary.errors] == [
            "unknown key 'promt' in <case>"
        ]
