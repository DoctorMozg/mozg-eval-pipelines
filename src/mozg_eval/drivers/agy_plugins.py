"""Renders Claude Code or Antigravity plugins into a trial's `~/.gemini/config/plugins/`."""

import json
import logging
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from mozg_eval.drivers.claude_plugins import (
    IGNORED,
    PluginRenderError,
    resolve_plugin_root,
)
from mozg_eval.spec.harness import read_frontmatter

log = logging.getLogger(__name__)

CAPTURE = Path(__file__).with_name("codex_hook_capture.py")
HOOK_COMMANDS = ".mzeval-hook-commands.json"

# Antigravity hooks split into tool-scoped (grouped by matcher) and flat lifecycle lists.
TOOL_HOOK_EVENTS = frozenset({"PreToolUse", "PostToolUse"})
FLAT_HOOK_EVENTS = frozenset({"SessionStart", "PreInvocation", "PostInvocation", "Stop"})

# Claude Code tool names mapped onto Antigravity tool names for PreToolUse / PostToolUse matchers.
_MATCHER_RENAMES: dict[str, tuple[str, ...]] = {
    "Bash": ("run_command",),
    "Read": ("read_file", "view_file"),
    "Write": ("write_file", "write_to_file"),
    "Edit": ("edit_file", "replace_file_content", "multi_replace_file_content", "sed_file"),
    "MultiEdit": ("edit_file", "replace_file_content", "multi_replace_file_content", "sed_file"),
    "Glob": ("find_by_name", "list_dir"),
    "Grep": ("grep_search",),
    "Agent": ("invoke_subagent",),
    "WebSearch": ("search_web",),
    "WebFetch": ("read_url_content",),
    "AskUserQuestion": ("ask_question",),
}


class PluginManifest(BaseModel):
    """Name and metadata accepted from Claude or native Antigravity plugin manifests."""

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    version: str = "0.0.0"
    description: str | None = None

    @classmethod
    def of(cls, source: Path) -> "PluginManifest":
        candidates = (
            source / ".antigravity-plugin" / "plugin.json",
            source / "plugin.json",
            source / ".claude-plugin" / "plugin.json",
        )
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            raise PluginRenderError(
                f"{source}: no plugin.json, .antigravity-plugin/plugin.json, "
                "or .claude-plugin/plugin.json"
            )
        try:
            return cls.model_validate_json(path.read_bytes())
        except ValidationError as exc:
            raise PluginRenderError(f"{path}: {exc.errors()[0]['msg']}") from exc


def rename_matcher(matcher: str) -> str:
    """Maps Claude tool names in a pipe-separated matcher onto Antigravity tool names."""
    if not matcher or matcher == "*":
        return matcher
    expanded = [
        mapped for part in matcher.split("|") for mapped in _MATCHER_RENAMES.get(part, (part,))
    ]
    return "|".join(dict.fromkeys(expanded))


def sanitize_agent_md(path: Path) -> str:
    """Keeps name/description/subagent frontmatter so Claude-only tool names never hang agy."""
    meta, body = read_frontmatter(path)
    front_data: dict[str, Any] = {
        "name": str(meta["name"]),
        "description": str(meta["description"]),
        "subagent": bool(meta.get("subagent", True)),
    }
    if "mainAgent" in meta:
        front_data["mainAgent"] = bool(meta["mainAgent"])
    if isinstance(meta.get("model"), str) and meta["model"] in ("inherit", "flash", "pro"):
        front_data["model"] = meta["model"]
    front = yaml.safe_dump(front_data, sort_keys=False)
    return f"---\n{front}---\n{body}"


def _capture_command(owner: str, event: str, key: str, commands: Path) -> str:
    args: Sequence[str] = (sys.executable, str(CAPTURE), owner, event, key, str(commands))
    return " ".join(f'"{arg}"' for arg in args)


def _rewrite_plugin_root(command: str, plugin_root: Path | None) -> str:
    if plugin_root is None:
        return command
    return command.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin_root))


def convert_claude_hooks(
    hooks: dict[str, list[Any]],
    owner: str,
    commands: Path,
    originals: dict[str, str],
    plugin_root: Path | None = None,
) -> dict[str, list[Any]]:
    """Converts Claude `{"<Event>": [...]}` hooks to Antigravity's hook-set shape, instrumented."""
    converted: dict[str, list[Any]] = {}
    for event, groups in hooks.items():
        if event in TOOL_HOOK_EVENTS:
            out_groups: list[dict[str, Any]] = []
            for g, group in enumerate(groups):
                if not isinstance(group, dict):
                    continue
                kept: list[dict[str, Any]] = []
                for h, handler in enumerate(group.get("hooks", [])):
                    if not isinstance(handler, dict):
                        continue
                    if (kind := handler.get("type", "command")) != "command":
                        log.warning("%s: %s hook of type %s dropped", owner, event, kind)
                        continue
                    key = f"{owner}:{event}:{g}:{h}"
                    originals[key] = _rewrite_plugin_root(str(handler["command"]), plugin_root)
                    entry = dict(handler)
                    entry["type"] = "command"
                    entry["command"] = _capture_command(owner, event, key, commands)
                    kept.append(entry)
                if kept:
                    out_group = dict(group)
                    if "matcher" in out_group and isinstance(out_group["matcher"], str):
                        out_group["matcher"] = rename_matcher(out_group["matcher"])
                    out_group["hooks"] = kept
                    out_groups.append(out_group)
            if out_groups:
                converted[event] = out_groups
        elif event in FLAT_HOOK_EVENTS:
            out_handlers: list[dict[str, Any]] = []
            for g, group in enumerate(groups):
                if not isinstance(group, dict):
                    continue
                # Claude nests handlers inside [{"hooks": [...]}]; Antigravity wants a flat list.
                raw_handlers = group.get("hooks") if "hooks" in group else [group]
                if not isinstance(raw_handlers, list):
                    continue
                for h, handler in enumerate(raw_handlers):
                    if not isinstance(handler, dict):
                        continue
                    if (kind := handler.get("type", "command")) != "command":
                        log.warning("%s: %s hook of type %s dropped", owner, event, kind)
                        continue
                    key = f"{owner}:{event}:{g}:{h}"
                    originals[key] = _rewrite_plugin_root(str(handler["command"]), plugin_root)
                    entry = dict(handler)
                    entry["type"] = "command"
                    entry["command"] = _capture_command(owner, event, key, commands)
                    out_handlers.append(entry)
            if out_handlers:
                converted[event] = out_handlers
        else:
            log.warning("%s: unsupported Antigravity hook event %s dropped", owner, event)
    return converted


def instrument_native_hooks(
    native: dict[str, Any],
    owner: str,
    commands: Path,
    originals: dict[str, str],
) -> dict[str, Any]:
    """Routes every command hook in an Antigravity-native `hooks.json` through the capture."""
    result: dict[str, Any] = {}
    for set_name, hook_set in native.items():
        if not isinstance(hook_set, dict):
            result[set_name] = hook_set
            continue
        out_set: dict[str, Any] = {}
        for event, value in hook_set.items():
            if event in TOOL_HOOK_EVENTS and isinstance(value, list):
                out_groups: list[Any] = []
                for g, group in enumerate(value):
                    if not isinstance(group, dict):
                        out_groups.append(group)
                        continue
                    out_group = dict(group)
                    kept: list[Any] = []
                    for h, handler in enumerate(group.get("hooks", [])):
                        if not isinstance(handler, dict):
                            continue
                        if (kind := handler.get("type", "command")) != "command":
                            log.warning("%s: %s hook of type %s dropped", owner, event, kind)
                            continue
                        key = f"{set_name}:{event}:{g}:{h}"
                        originals[key] = str(handler["command"])
                        entry = dict(handler)
                        entry["command"] = _capture_command(owner, event, key, commands)
                        kept.append(entry)
                    out_group["hooks"] = kept
                    out_groups.append(out_group)
                out_set[event] = out_groups
            elif event in FLAT_HOOK_EVENTS and isinstance(value, list):
                kept_flat: list[Any] = []
                for h, handler in enumerate(value):
                    if not isinstance(handler, dict):
                        continue
                    if (kind := handler.get("type", "command")) != "command":
                        log.warning("%s: %s hook of type %s dropped", owner, event, kind)
                        continue
                    key = f"{set_name}:{event}:{h}"
                    originals[key] = str(handler["command"])
                    entry = dict(handler)
                    entry["command"] = _capture_command(owner, event, key, commands)
                    kept_flat.append(entry)
                out_set[event] = kept_flat
            else:
                out_set[event] = value
        result[set_name] = out_set
    return result


class AgyPlugins:
    """Installs Claude or Antigravity plugins under `<home>/.gemini/config/plugins/`."""

    def __init__(self, plugins_dir: Path) -> None:
        self.plugins_dir = plugins_dir
        self.names: list[str] = []

    def add(self, source: Path) -> Path:
        manifest = PluginManifest.of(source)
        name = manifest.name
        if name in self.names:
            raise PluginRenderError(f"{source}: a plugin named {name} is already in this trial")
        target = self.plugins_dir / name
        shutil.copytree(source, target, ignore=IGNORED)
        # Antigravity discovers native plugins via plugin.json or .antigravity-plugin/plugin.json.
        if (
            not (target / "plugin.json").is_file()
            and not (target / ".antigravity-plugin" / "plugin.json").is_file()
        ):
            (target / "plugin.json").write_text(
                manifest.model_dump_json(exclude_none=True), encoding="utf-8"
            )
        resolve_plugin_root(target, target)
        self._sanitize_agents(target)
        self._prepare_hooks(target, name)
        self._prepare_mcp(target)
        self.names.append(name)
        log.debug("installed Antigravity plugin %s from %s", name, source)
        return target

    @staticmethod
    def _sanitize_agents(plugin: Path) -> None:
        agents_dir = plugin / "agents"
        if not agents_dir.is_dir():
            return
        for agent_file in sorted(agents_dir.glob("*.md")):
            try:
                meta, _ = read_frontmatter(agent_file)
            except (ValueError, yaml.YAMLError):
                continue
            if meta.get("name") and meta.get("description"):
                agent_file.write_text(sanitize_agent_md(agent_file), encoding="utf-8")

    @staticmethod
    def _prepare_hooks(plugin: Path, name: str) -> None:
        """Antigravity loads `<plugin>/hooks.json`; instrument native or translated Claude hooks."""
        root_hooks = plugin / "hooks.json"
        claude_hooks = plugin / "hooks" / "hooks.json"
        commands = plugin / HOOK_COMMANDS
        originals: dict[str, str] = {}
        if root_hooks.is_file():
            raw = json.loads(root_hooks.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = instrument_native_hooks(raw, name, commands, originals)
                commands.write_text(json.dumps(originals), encoding="utf-8")
                root_hooks.write_text(json.dumps(data, indent=2), encoding="utf-8")
        elif claude_hooks.is_file():
            raw = json.loads(claude_hooks.read_text(encoding="utf-8"))
            hook_map = raw.get("hooks", {}) if isinstance(raw, dict) else {}
            if isinstance(hook_map, dict):
                converted = convert_claude_hooks(hook_map, name, commands, originals, plugin)
                if converted:
                    commands.write_text(json.dumps(originals), encoding="utf-8")
                    root_hooks.write_text(json.dumps({name: converted}, indent=2), encoding="utf-8")

    @staticmethod
    def _prepare_mcp(plugin: Path) -> None:
        """Antigravity reads `<plugin>/mcp_config.json`; translate Claude `.mcp.json` when alone."""
        target = plugin / "mcp_config.json"
        claude_mcp = plugin / ".mcp.json"
        if target.is_file() or not claude_mcp.is_file():
            return
        text = claude_mcp.read_text(encoding="utf-8").replace("${CLAUDE_PLUGIN_ROOT}", str(plugin))
        raw = json.loads(text)
        if isinstance(raw, dict):
            servers = raw.get("mcpServers", raw)
            if isinstance(servers, dict):
                target.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
