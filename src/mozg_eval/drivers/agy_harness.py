"""Writes a harness into a trial's Antigravity config dir (`~/.gemini/config` under its HOME)."""

import json
import logging
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mozg_eval.drivers.agy_plugins import (
    HOOK_COMMANDS,
    convert_claude_hooks,
    instrument_native_hooks,
    sanitize_agent_md,
)
from mozg_eval.drivers.harness_parts import expand_env, hooks_of, write_instructions
from mozg_eval.drivers.protocol import AgentError
from mozg_eval.spec.harness import Harness, HttpServer

log = logging.getLogger(__name__)


class AgyHarness:
    def __init__(self, harness: Harness) -> None:
        self.harness = harness

    def materialize(self, config_dir: Path, env: Mapping[str, str]) -> None:
        """Native files first, then neutral parts merged onto what native already wrote."""
        harness = self.harness
        config_dir.mkdir(parents=True, exist_ok=True)
        native = harness.native.get("agy")
        if native is not None:
            ignore = shutil.ignore_patterns("hooks.json", "mcp_config.json")
            shutil.copytree(native, config_dir, dirs_exist_ok=True, ignore=ignore)
        write_instructions(harness, config_dir / "AGENTS.md", "Antigravity")
        for folder in harness.skills:
            shutil.copytree(folder, config_dir / "skills" / folder.name, dirs_exist_ok=True)
        for path in harness.agents:
            (config_dir / "agents").mkdir(parents=True, exist_ok=True)
            (config_dir / "agents" / path.name).write_text(
                sanitize_agent_md(path), encoding="utf-8"
            )
        self._write_hooks(config_dir, native / "hooks.json" if native else None)
        self._write_mcp(config_dir, native / "mcp_config.json" if native else None, env)
        log.info("harness %s written to %s", harness.name, config_dir)

    def _write_hooks(self, config_dir: Path, native_hooks: Path | None) -> None:
        """Every hook, native ones too, runs through the capture script that logs it."""
        commands = config_dir / HOOK_COMMANDS
        originals: dict[str, str] = {}
        merged: dict[str, Any] = {}
        owner = f"harness {self.harness.name}"
        if native_hooks is not None and native_hooks.is_file():
            raw = _read_json(native_hooks)
            merged |= instrument_native_hooks(raw, owner, commands, originals)
        if harness_hooks := hooks_of(self.harness):
            converted = convert_claude_hooks(harness_hooks, owner, commands, originals)
            if converted:
                merged[f"mzeval-{self.harness.name}"] = converted
        if not merged:
            return
        commands.write_text(json.dumps(originals), encoding="utf-8")
        (config_dir / "hooks.json").write_text(json.dumps(merged, indent=2), encoding="utf-8")

    def _write_mcp(self, config_dir: Path, native_mcp: Path | None, env: Mapping[str, str]) -> None:
        """Native mcp_config.json servers, then the manifest's MCP servers."""
        servers: dict[str, Any] = {}
        if native_mcp is not None and native_mcp.is_file():
            raw = _read_json(native_mcp)
            native_servers = raw.get("mcpServers", {})
            if not isinstance(native_servers, dict):
                raise AgentError(f"{native_mcp}: mcpServers is not a JSON object")
            servers |= native_servers
        for name, server in self.harness.manifest.mcp.items():
            if isinstance(server, HttpServer):
                entry: dict[str, Any] = {"url": server.url}
                if server.headers:
                    entry["headers"] = {k: expand_env(v, env) for k, v in server.headers.items()}
                servers[name] = entry
            else:
                servers[name] = {
                    "command": server.command,
                    "args": list(server.args),
                    "env": {k: expand_env(v, env) for k, v in server.env.items()},
                }
        if servers:
            (config_dir / "mcp_config.json").write_text(
                json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8"
            )


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AgentError(f"{path} is not a JSON object")
    return data
