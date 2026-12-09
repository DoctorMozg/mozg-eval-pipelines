import json
import os
import subprocess
from pathlib import Path

import pytest

from mozg_eval.drivers.agy_harness import AgyHarness
from mozg_eval.drivers.agy_plugins import HOOK_COMMANDS
from mozg_eval.spec.harness import HARNESS_FILENAME, HarnessLoader, read_frontmatter

MANIFEST = """\
schema: mzeval-harness/1
name: rules
mcp:
  docs: {command: npx, args: [docs-mcp], env: {TOKEN: '${DOCS_TOKEN}'}}
  search: {url: 'https://mcp.example.com', headers: {Authorization: 'Bearer ${SEARCH_KEY}'}}
"""
HOOKS = {
    "hooks": {
        "PostToolUse": [
            {
                "matcher": "Write|Edit",
                "hooks": [{"type": "command", "command": "bash ${HARNESS_ROOT}/scripts/nudge.sh"}],
            }
        ],
        "SessionStart": [{"hooks": [{"type": "command", "command": "echo boot"}]}],
    }
}
NATIVE_HOOKS = {
    "native-gate": {
        "Stop": [{"type": "command", "command": "echo native-stop"}],
    }
}
NATIVE_MCP = {"mcpServers": {"native": {"command": "x"}}}
ENV = {"DOCS_TOKEN": "t0k", "SEARCH_KEY": "s3c"}


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    root = tmp_path / "harness"
    files = {
        HARNESS_FILENAME: MANIFEST,
        "instructions/10-git.md": "---\npaths: ['*.py']\n---\nKeep commits short.\n",
        "instructions/20-style.md": "Comments say why.\n",
        "skills/changelog/SKILL.md": "---\nname: changelog\ndescription: d\n---\n",
        "agents/reviewer.md": (
            "---\nname: reviewer\ndescription: Reviews.\ntools: [Read, Bash]\n---\nReview diffs.\n"
        ),
        "hooks.json": json.dumps(HOOKS),
        "scripts/nudge.sh": "echo nudge\n",
        "native/agy/AGENTS.md": "Native first.\n",
        "native/agy/hooks.json": json.dumps(NATIVE_HOOKS),
        "native/agy/mcp_config.json": json.dumps(NATIVE_MCP),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    cfg = tmp_path / "home" / ".gemini" / "config"
    AgyHarness(HarnessLoader().load(root)).materialize(cfg, ENV)
    return cfg


class TestMaterialize:
    def test_instructions_follow_native_agents_md_in_file_order(self, config_dir: Path) -> None:
        text = (config_dir / "AGENTS.md").read_text()

        assert text == "Native first.\n\nKeep commits short.\n\nComments say why.\n"

    def test_skills_and_sanitized_agents_land_under_gemini_config(self, config_dir: Path) -> None:
        assert (config_dir / "skills" / "changelog" / "SKILL.md").is_file()
        meta, body = read_frontmatter(config_dir / "agents" / "reviewer.md")
        assert meta == {"name": "reviewer", "description": "Reviews.", "subagent": True}
        assert body == "Review diffs.\n"

    def test_mcp_merges_native_and_manifest_servers_with_env_expansion(
        self, config_dir: Path
    ) -> None:
        mcp = json.loads((config_dir / "mcp_config.json").read_text())

        assert mcp == {
            "mcpServers": {
                "native": {"command": "x"},
                "docs": {"command": "npx", "args": ["docs-mcp"], "env": {"TOKEN": "t0k"}},
                "search": {
                    "url": "https://mcp.example.com",
                    "headers": {"Authorization": "Bearer s3c"},
                },
            }
        }

    def test_hooks_merge_native_and_harness_and_capture_both(
        self, config_dir: Path, tmp_path: Path
    ) -> None:
        hooks = json.loads((config_dir / "hooks.json").read_text())
        assert "native-gate" in hooks
        assert "mzeval-rules" in hooks
        (post_group,) = hooks["mzeval-rules"]["PostToolUse"]
        assert "write_file" in post_group["matcher"]
        assert "edit_file" in post_group["matcher"]
        assert (config_dir / HOOK_COMMANDS).is_file()

        log_path = tmp_path / "hooks.jsonl"
        env = os.environ | {"MZEVAL_HOOK_LOG": str(log_path)}
        res_post = subprocess.run(
            post_group["hooks"][0]["command"],
            shell=True,
            input="{}",
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        res_stop = subprocess.run(
            hooks["native-gate"]["Stop"][0]["command"],
            shell=True,
            input="{}",
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

        assert (res_post.returncode, res_post.stdout) == (0, "nudge\n")
        assert (res_stop.returncode, res_stop.stdout) == (0, "native-stop\n")
        events = [json.loads(line)["event"] for line in log_path.read_text().splitlines()]
        assert events == ["PostToolUse", "Stop"]
