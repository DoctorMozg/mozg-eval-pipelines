"""Antigravity CLI driver: `agy --output-format stream-json` in an isolated temp HOME."""

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, JsonValue, ValidationError

from mozg_eval.drivers import process
from mozg_eval.drivers.agy_harness import AgyHarness
from mozg_eval.drivers.agy_plugins import AgyPlugins
from mozg_eval.drivers.claude_plugins import PluginRenderError
from mozg_eval.drivers.codex import HookLog
from mozg_eval.drivers.process import ChildProcess
from mozg_eval.drivers.protocol import MAX_TURNS_REASON, AgentError, Capabilities, TrialRequest
from mozg_eval.events.models import (
    End,
    Error,
    Log,
    Message,
    Payload,
    SkillActivated,
    SubagentSpawned,
    ToolCall,
    ToolResult,
    Usage,
    bare_name,
)
from mozg_eval.spec.harness import HarnessLoader
from mozg_eval.spec.models import ToolKind

log = logging.getLogger(__name__)

AGY_TOOL_KINDS: dict[str, ToolKind] = {
    "read_file": "read",
    "view_file": "read",
    "view_file_outline": "read",
    "view_code_item": "read",
    "write_file": "write",
    "write_to_file": "write",
    "edit_file": "edit",
    "replace_file_content": "edit",
    "multi_replace_file_content": "edit",
    "sed_file": "edit",
    "notebook_edit": "edit",
    "find_by_name": "glob",
    "list_dir": "glob",
    "grep_search": "grep",
    "run_command": "shell",
    "ask_question": "ask_user",
    "search_web": "web_search",
    "read_url_content": "web_fetch",
    "invoke_subagent": "subagent",
}

# Tool kinds whose parameters we normalize onto Claude Code's canonical field names.
AGY_TOOL_INPUT: list[ToolKind] = [
    "read",
    "write",
    "edit",
    "glob",
    "grep",
    "shell",
    "web_search",
    "web_fetch",
]

# Skills appear as files; reading SKILL.md from the trial config or workspace fires one.
_SKILL_READ = re.compile(
    r"(?:/\.gemini/config(?:/plugins/[^/\s]+)?|/\.agents)/skills/([^/\s'\"]+)/SKILL\.md"
)
_EXIT_CODE = re.compile(r"^Command exited with code (\d+)\.")
_SLASH = re.compile(r"^/([a-z0-9-]+):([a-z0-9-]+)(?:\s+|$)")
_MAX_TURNS_END = End(status="ok", reason=MAX_TURNS_REASON)
_SSH_VARS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")

# Parameter renames from Antigravity's PascalCase names onto Claude Code's canonical names.
_INPUT_RENAMES: dict[ToolKind, dict[str, str]] = {
    "read": {"Path": "file_path", "TargetFile": "file_path", "AbsolutePath": "file_path"},
    "write": {"Path": "file_path", "TargetFile": "file_path", "AbsolutePath": "file_path"},
    "edit": {"Path": "file_path", "TargetFile": "file_path", "AbsolutePath": "file_path"},
    "glob": {"Pattern": "pattern", "SearchDirectory": "path", "DirectoryPath": "path"},
    "grep": {"Query": "pattern", "SearchPath": "path"},
    "shell": {"CommandLine": "command"},
    "web_search": {"Query": "query"},
    "web_fetch": {"Url": "url"},
}


class _Loose(BaseModel, extra="ignore"):
    """Reads only the fields we map; raw.jsonl keeps the rest."""


class _Init(_Loose):
    cwd: str = ""
    model: str = ""
    agent: str = ""
    permission_mode: str = ""
    tools: list[str] = []


class _ToolError(_Loose):
    type: str = ""
    message: str = ""


class _ToolInfo(_Loose):
    name: str = ""
    parameters: dict[str, JsonValue] = {}
    output: str = ""
    error: _ToolError | None = None


class _SubagentEntry(_Loose):
    type_name: str = ""
    role: str = ""
    initial_prompt: str = ""
    conversation_id: str = ""


class _SubagentInfo(_Loose):
    subagents: list[_SubagentEntry] = []


class _Usage(_Loose):
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    total_tokens: int = 0


class _StepUpdate(_Loose):
    conversation_id: str = ""
    step_index: int = 0
    state: str = ""
    step_type: str = ""
    tool_name: str = ""
    text_delta: str = ""
    tool_info: _ToolInfo | None = None
    subagent_info: _SubagentInfo | None = None
    usage: _Usage | None = None


class _Result(_Loose):
    conversation_id: str = ""
    status: str = ""
    response: str = ""
    error: str = ""
    usage: _Usage | None = None


class AgyLine(_Loose):
    event: str
    conversation_id: str = ""
    init: _Init | None = None
    step_update: _StepUpdate | None = None
    result: _Result | None = None


def agy_prompt(prompt: str) -> str:
    """`/plugin:skill args` names a Claude skill; rewrite it so agy reads the skill visibly."""
    direct = _SLASH.match(prompt)
    if direct is None:
        return prompt
    plugin, skill = direct.group(1, 2)
    return (
        f"Use the {skill} skill from {plugin}.\n"
        "Use the arguments below wherever the skill refers to arguments or the user's request.\n"
        f"<skill_arguments>\n{prompt[direct.end() :]}\n</skill_arguments>"
    )


def _normalize_input(
    kind: ToolKind | Literal["other"], params: Mapping[str, JsonValue]
) -> dict[str, JsonValue]:
    if kind == "other":
        return dict(params)
    renames = _INPUT_RENAMES.get(kind, {})
    normalized: dict[str, JsonValue] = {}
    for key, value in params.items():
        target = renames.get(key, key)
        if target not in normalized or target == key:
            normalized[target] = value
    return normalized


def isolated_env(base: Mapping[str, str], home: Path, real_gemini: Path) -> dict[str, str]:
    """The parent env minus Antigravity/Claude session state, with HOME in `home`."""
    # When D-Bus Secret Service is reachable, inherited SSH_* vars would make agy skip the keyring.
    drop_ssh = _SSH_VARS if base.get("DBUS_SESSION_BUS_ADDRESS") else ()
    env = {
        key: value
        for key, value in base.items()
        if not key.startswith(("ANTIGRAVITY_", "AGY_", "CLAUDE"))
        and key != "GEMINI_HOME"
        and key not in drop_ssh
    }
    path = base.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(
        p for p in path if not p or not Path(p).is_relative_to(real_gemini)
    )
    env["HOME"] = str(home)
    return env


class AgyStream:
    """Maps `agy --output-format stream-json` lines onto canonical events; one per trial."""

    def __init__(self, max_turns: int) -> None:
        self.max_turns = max_turns
        self.messages = 0
        self.calls = 0
        self._started: set[int] = set()
        self._skills: set[str] = set()
        self._text: dict[int, list[str]] = {}
        self._had_message = False

    def normalize(self, line: AgyLine) -> list[Payload]:
        match line.event:
            case "init" if line.init is not None:
                parts = ["agy"]
                if line.init.model:
                    parts.append(f"model {line.init.model}")
                if line.init.permission_mode:
                    parts.append(f"permission {line.init.permission_mode}")
                return [Log(level="info", text=", ".join(parts))]
            case "step_update" if line.step_update is not None:
                return self._step(line.step_update)
            case "result" if line.result is not None:
                return self._result(line.result)
        return []

    def _step(self, step: _StepUpdate) -> list[Payload]:
        if step.step_type == "agent_response":
            return self._agent_response(step)
        if step.step_type in ("tool", "subagent") or step.tool_name:
            return self._tool_step(step)
        return []

    def _agent_response(self, step: _StepUpdate) -> list[Payload]:
        buf = self._text.setdefault(step.step_index, [])
        if step.text_delta:
            buf.append(step.text_delta)
        if step.state != "DONE":
            return []
        text = "".join(self._text.pop(step.step_index, []))
        if not text:
            return []
        self.messages += 1
        if self.messages > self.max_turns:
            return [_MAX_TURNS_END]
        self._had_message = True
        return [Message(role="assistant", text=text)]

    def _tool_step(self, step: _StepUpdate) -> list[Payload]:
        if step.state != "DONE":
            if step.step_index in self._started:
                return []
            self._started.add(step.step_index)
            return self._begin_tool(step)
        events: list[Payload] = []
        if step.step_index not in self._started:
            self._started.add(step.step_index)
            events = self._begin_tool(step)
            if _MAX_TURNS_END in events:
                return events
        events.append(self._tool_result(step))
        return events

    def _begin_tool(self, step: _StepUpdate) -> list[Payload]:
        self.calls += 1
        if self.calls > self.max_turns:
            return [_MAX_TURNS_END]
        step_id = f"step-{step.step_index}"
        name = step.tool_info.name if step.tool_info and step.tool_info.name else step.tool_name
        if step.step_type == "subagent" or name == "invoke_subagent":
            return self._subagent_call(step_id, name or "invoke_subagent", step.subagent_info)
        kind: ToolKind | Literal["other"] = AGY_TOOL_KINDS.get(name, "other")
        raw_params = step.tool_info.parameters if step.tool_info else {}
        tool_input = _normalize_input(kind, raw_params)
        events: list[Payload] = [ToolCall(id=step_id, kind=kind, name=name, input=tool_input)]
        events.extend(self._infer_skills(kind, tool_input))
        return events

    def _subagent_call(self, step_id: str, name: str, info: _SubagentInfo | None) -> list[Payload]:
        entries = info.subagents if info is not None else []
        tool_input: dict[str, JsonValue] = {}
        if len(entries) == 1:
            first = entries[0]
            tool_input = {
                "subagent_type": first.type_name,
                "role": first.role,
                "prompt": first.initial_prompt,
            }
        elif entries:
            tool_input = {
                "subagents": [
                    {"subagent_type": e.type_name, "role": e.role, "prompt": e.initial_prompt}
                    for e in entries
                ]
            }
        events: list[Payload] = [ToolCall(id=step_id, kind="subagent", name=name, input=tool_input)]
        for entry in entries:
            if entry.type_name:
                events.append(
                    SubagentSpawned(subagent=bare_name(entry.type_name), evidence="native")
                )
        return events

    def _infer_skills(
        self, kind: ToolKind | Literal["other"], tool_input: Mapping[str, JsonValue]
    ) -> list[Payload]:
        target: str | None = None
        if kind == "read" and isinstance(path := tool_input.get("file_path"), str):
            target = path
        elif kind == "shell" and isinstance(cmd := tool_input.get("command"), str):
            target = cmd
        if target is None:
            return []
        found: list[Payload] = []
        for skill in _SKILL_READ.findall(target):
            if skill not in self._skills:
                self._skills.add(skill)
                found.append(SkillActivated(skill=skill, evidence="inferred"))
        return found

    @staticmethod
    def _tool_result(step: _StepUpdate) -> ToolResult:
        step_id = f"step-{step.step_index}"
        if step.tool_info is not None:
            info = step.tool_info
            if info.error is not None:
                detail = info.output or (
                    f"{info.error.type}: {info.error.message}"
                    if info.error.type and info.error.message
                    else info.error.message or info.error.type
                )
                return ToolResult(id=step_id, ok=False, output=detail)
            ok = True
            if step.tool_name == "run_command" and (m := _EXIT_CODE.match(info.output)):
                ok = int(m.group(1)) == 0
            return ToolResult(id=step_id, ok=ok, output=info.output)
        if step.subagent_info is not None:
            ids = [s.conversation_id for s in step.subagent_info.subagents if s.conversation_id]
            return ToolResult(id=step_id, ok=True, output=", ".join(ids))
        return ToolResult(id=step_id, ok=True, output="")

    def _result(self, result: _Result) -> list[Payload]:
        payloads: list[Payload] = []
        if not self._had_message and result.response:
            self._had_message = True
            payloads.append(Message(role="assistant", text=result.response))
        if result.usage is not None:
            usage = result.usage
            # Antigravity reports non-cached input separately from cache_read_tokens.
            total_in = usage.input_tokens + usage.cache_read_tokens
            payloads.append(
                Usage(input_tokens=total_in, output_tokens=usage.output_tokens, cost_usd=None)
            )
        if result.status == "SUCCESS":
            payloads.append(End(status="ok"))
        else:
            reason = result.error or result.status or "error"
            payloads.append(Error(message=reason))
            payloads.append(End(status="error", reason=reason))
        return payloads


class AgyDriver:
    name = "agy"
    capabilities = Capabilities(
        skills="inferred",
        subagents="native",
        hooks="native",
        usage="tokens",
        isolation="home",
        host_shell=True,
        tools=sorted(set(AGY_TOOL_KINDS.values())),
        tool_input=list(AGY_TOOL_INPUT),
        harness=["instructions", "skills", "agents", "hooks", "mcp", "plugins"],
    )

    def __init__(self, home: Path, raw_dir: Path, executable: str = "agy") -> None:
        self.home = home
        self.raw_dir = raw_dir
        self.executable = executable
        self._child = ChildProcess("agy", raw_dir)

    async def version(self) -> str:
        process = await asyncio.create_subprocess_exec(
            self.executable, "--version", stdout=asyncio.subprocess.PIPE, env=self._env()
        )
        out, _ = await process.communicate()
        if process.returncode != 0:
            raise AgentError(f"{self.executable} --version exited with {process.returncode}")
        return out.decode().strip()

    def command(self, request: TrialRequest) -> list[str]:
        argv = [
            self.executable,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--sandbox",
        ]
        if request.model:
            model, _, effort = request.model.partition("#")
            argv += ["--model", model]
            if effort:
                argv += ["--effort", effort]
        return argv

    async def run(self, request: TrialRequest) -> AsyncIterator[Payload]:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        env = self._env() | request.env
        env["MZEVAL_HOOK_LOG"] = str(self.raw_dir / "hooks.jsonl")
        config_dir = self.home / ".gemini" / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        if request.harness:
            harness = HarnessLoader().load(Path(request.harness))
            AgyHarness(harness).materialize(config_dir, env)
        if request.append_system_prompt:
            self._append_instructions(config_dir / "AGENTS.md", request.append_system_prompt)
        if request.tools is not None:
            tools = ", ".join(request.tools)
            yield Log(level="info", text=f"agy offers its own tools; [{tools}] is not enforced")
        try:
            self._install_plugins(request.plugins, config_dir / "plugins")
        except PluginRenderError as exc:
            yield Error(message=str(exc))
            yield End(status="error", reason="plugin install failed")
            return
        stream = AgyStream(request.limits.max_turns)
        hooks = HookLog(self.raw_dir / "hooks.jsonl")
        ended = False
        exit_timer: asyncio.TimerHandle | None = None
        prompt_line = (
            json.dumps({"event": "user", "message": {"content": agy_prompt(request.prompt)}}) + "\n"
        ).encode("utf-8")
        async for raw_line in self._child.lines(
            self.command(request), cwd=request.workspace, env=env, stdin=prompt_line
        ):
            for payload in hooks.new_events():
                yield payload
            if ended:
                continue
            try:
                line = AgyLine.model_validate_json(raw_line)
            except ValidationError:
                text = raw_line.decode(errors="replace").strip()[:200]
                yield Log(level="warning", text=f"agy printed a non-event line: {text}")
                continue
            for payload in stream.normalize(line):
                yield payload
                if isinstance(payload, End):
                    ended = True
                    if payload.reason == MAX_TURNS_REASON:
                        self._child.terminate(MAX_TURNS_REASON)
                    else:
                        # Stop hooks run after the turn; give them time to finish.
                        exit_timer = asyncio.get_running_loop().call_later(
                            process.CANCEL_GRACE_S, self._child.terminate, "no exit after its end"
                        )
                    break
        if exit_timer is not None:
            exit_timer.cancel()
        for payload in hooks.new_events():
            yield payload
        code = self._child.returncode
        if code is not None and code > 0 and not ended:
            yield Error(message=f"agy exited with code {code}; see stderr.log")

    async def cancel(self, reason: str) -> None:
        self._child.terminate(reason)

    def _env(self) -> dict[str, str]:
        real_gemini = Path(os.environ.get("GEMINI_HOME", Path.home() / ".gemini"))
        return isolated_env(os.environ, self.home, real_gemini)

    @staticmethod
    def _append_instructions(path: Path, extra: str) -> None:
        existing = path.read_text(encoding="utf-8").rstrip() if path.exists() else ""
        text = f"{existing}\n\n{extra.strip()}\n" if existing else f"{extra.strip()}\n"
        path.write_text(text, encoding="utf-8")

    @staticmethod
    def _install_plugins(plugins: list[str], plugins_dir: Path) -> None:
        if not plugins:
            return
        installer = AgyPlugins(plugins_dir)
        for plugin in plugins:
            installer.add(Path(plugin))
        log.info("installed %d plugins into %s", len(installer.names), plugins_dir)
