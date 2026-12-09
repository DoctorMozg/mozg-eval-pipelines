import json
import os
import subprocess
from pathlib import Path

import pytest

from mozg_eval.drivers.agy_plugins import (
    HOOK_COMMANDS,
    AgyPlugins,
    PluginManifest,
    rename_matcher,
    sanitize_agent_md,
)
from mozg_eval.drivers.claude_plugins import PluginRenderError
from mozg_eval.spec.harness import read_frontmatter


class TestRenameMatcher:
    def test_claude_tools_map_to_antigravity_tools_without_duplicates(self) -> None:
        assert rename_matcher("Write|Edit|MultiEdit|Bash") == (
            "write_file|write_to_file|edit_file|replace_file_content|"
            "multi_replace_file_content|sed_file|run_command"
        )

    def test_wildcard_and_unknown_matchers_pass_through(self) -> None:
        assert rename_matcher("*") == "*"
        assert rename_matcher("") == ""
        assert rename_matcher("browser_.*") == "browser_.*"


class TestSanitizeAgent:
    def test_drops_claude_only_tools_and_keeps_core_fields(self, tmp_path: Path) -> None:
        agent = tmp_path / "reviewer.md"
        agent.write_text(
            "---\nname: reviewer\ndescription: Reviews code.\ntools: [Read, Bash]\n"
            "model: flash\n---\nCheck every diff.\n"
        )

        rendered = tmp_path / "out.md"
        rendered.write_text(sanitize_agent_md(agent))
        meta, body = read_frontmatter(rendered)

        assert meta == {
            "name": "reviewer",
            "description": "Reviews code.",
            "subagent": True,
            "model": "flash",
        }
        assert body == "Check every diff.\n"


class TestAgyPlugins:
    def test_renders_claude_plugin_with_root_manifest_skills_and_hooks(
        self, claude_plugin: Path, tmp_path: Path
    ) -> None:
        (claude_plugin / "agents").mkdir()
        (claude_plugin / "agents" / "helper.md").write_text(
            "---\nname: helper\ndescription: Helps.\ntools: [Read]\n---\nHelp out.\n"
        )
        plugins_dir = tmp_path / "plugins"
        target = AgyPlugins(plugins_dir).add(claude_plugin)

        assert target == plugins_dir / "notes"
        assert json.loads((target / "plugin.json").read_text())["name"] == "notes"
        assert not (target / ".git").exists()
        skill_text = (target / "skills" / "note" / "SKILL.md").read_text()
        assert f"Run {target}/scripts/save.sh" in skill_text

        meta, _ = read_frontmatter(target / "agents" / "helper.md")
        assert "tools" not in meta
        assert meta["subagent"] is True

        hooks = json.loads((target / "hooks.json").read_text())["notes"]
        # SessionStart is flattened; PostToolUse stays grouped with renamed matchers.
        assert isinstance(hooks["SessionStart"], list)
        assert hooks["SessionStart"][0]["type"] == "command"
        assert len(hooks["PostToolUse"]) == 1
        group = hooks["PostToolUse"][0]
        assert "write_file" in group["matcher"]
        assert "run_command" in group["matcher"]
        assert len(group["hooks"]) == 1  # prompt hook dropped

        # Running the instrumented SessionStart hook captures its stdout to MZEVAL_HOOK_LOG.
        hook_log = tmp_path / "hooks.jsonl"
        env = {k: v for k, v in os.environ.items() if k != "PLUGIN_ROOT"}
        result = subprocess.run(
            hooks["SessionStart"][0]["command"],
            shell=True,
            input="{}",
            capture_output=True,
            text=True,
            env=env | {"MZEVAL_HOOK_LOG": str(hook_log)},
            check=False,
        )
        assert (result.returncode, result.stdout) == (0, "started\n")
        record = json.loads(hook_log.read_text())
        assert (record["plugin"], record["event"], record["stdout"]) == (
            "notes",
            "SessionStart",
            "started\n",
        )
        assert (target / HOOK_COMMANDS).is_file()

    def test_accepts_native_antigravity_plugin_and_instruments_hooks(self, tmp_path: Path) -> None:
        source = tmp_path / "src" / "native-plugin"
        (source / ".antigravity-plugin").mkdir(parents=True)
        (source / ".antigravity-plugin" / "plugin.json").write_text('{"name": "native-plugin"}')
        (source / "hooks.json").write_text(
            json.dumps(
                {
                    "gate": {
                        "PreToolUse": [
                            {
                                "matcher": "run_command",
                                "hooks": [{"type": "command", "command": "echo ok"}],
                            }
                        ],
                        "Stop": [{"type": "command", "command": "echo stopped"}],
                    }
                }
            )
        )

        target = AgyPlugins(tmp_path / "plugins").add(source)

        assert PluginManifest.of(source).name == "native-plugin"
        assert not (target / "plugin.json").exists()
        hooks = json.loads((target / "hooks.json").read_text())["gate"]
        hook_log = tmp_path / "hooks.jsonl"
        res = subprocess.run(
            hooks["Stop"][0]["command"],
            shell=True,
            input="{}",
            capture_output=True,
            text=True,
            env=os.environ | {"MZEVAL_HOOK_LOG": str(hook_log)},
            check=False,
        )
        assert (res.returncode, res.stdout) == (0, "stopped\n")
        assert json.loads(hook_log.read_text())["event"] == "Stop"

    def test_translates_claude_dot_mcp_json_to_mcp_config(self, tmp_path: Path) -> None:
        source = tmp_path / "src" / "with-mcp"
        (source / ".claude-plugin").mkdir(parents=True)
        (source / ".claude-plugin" / "plugin.json").write_text('{"name": "with-mcp"}')
        (source / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"srv": {"command": "${CLAUDE_PLUGIN_ROOT}/bin/srv"}}})
        )

        target = AgyPlugins(tmp_path / "plugins").add(source)

        mcp = json.loads((target / "mcp_config.json").read_text())
        assert mcp == {"mcpServers": {"srv": {"command": f"{target}/bin/srv"}}}

    def test_duplicate_or_manifestless_plugin_raises(
        self, claude_plugin: Path, tmp_path: Path
    ) -> None:
        installer = AgyPlugins(tmp_path / "plugins")
        installer.add(claude_plugin)
        with pytest.raises(PluginRenderError, match="already in this trial"):
            installer.add(claude_plugin)

        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(PluginRenderError, match=r"no plugin\.json"):
            installer.add(empty)
