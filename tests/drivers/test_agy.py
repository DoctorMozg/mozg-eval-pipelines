import asyncio
import json
import time
from pathlib import Path
from typing import Any, Protocol

import pytest

from mozg_eval.drivers import process
from mozg_eval.drivers.agy import AgyDriver, AgyLine, AgyStream, agy_prompt, isolated_env
from mozg_eval.drivers.protocol import Limits, TrialRequest
from mozg_eval.events.models import (
    End,
    Error,
    Event,
    HookFired,
    Log,
    Message,
    Payload,
    SkillActivated,
    SubagentSpawned,
    ToolCall,
    ToolResult,
    Usage,
)
from mozg_eval.runner.trial import TrialRunner
from mozg_eval.spec.models import ToolKind
from mozg_eval.storage.disk import DiskEventStore

SKILL_FIRE = Path(__file__).with_name("fixtures") / "agy_skill_fire.jsonl"
SKILL_MD = "/tmp/mzeval-trial/home/.gemini/config/plugins/probe/skills/probe-skill/SKILL.md"


def replay(path: Path, max_turns: int = 10) -> list[Payload]:
    stream = AgyStream(max_turns)
    lines = path.read_text().splitlines()
    return [p for line in lines for p in stream.normalize(AgyLine.model_validate_json(line))]


def step(stream: AgyStream, **fields: object) -> list[Payload]:
    return stream.normalize(AgyLine.model_validate({"event": "step_update", "step_update": fields}))


class TestNormalize:
    def test_recorded_skill_run_maps_to_canonical_events(self) -> None:
        events = replay(SKILL_FIRE)

        assert [type(e) for e in events] == [
            Log,
            ToolCall,
            SkillActivated,
            ToolResult,
            Message,
            Usage,
            End,
        ]
        assert events[0] == Log(
            level="info", text="agy, model gemini-4-hydrogen-low, permission always-proceed"
        )
        assert events[1] == ToolCall(
            id="step-2",
            kind="read",
            name="read_file",
            input={"file_path": SKILL_MD},
        )
        assert events[2] == SkillActivated(skill="probe-skill", evidence="inferred")
        assert events[3] == ToolResult(id="step-2", ok=True, output="5 lines, 107 bytes")
        assert events[4] == Message(role="assistant", text="kestrel-east-7\n")
        assert events[5] == Usage(input_tokens=12632 + 8294, output_tokens=204, cost_usd=None)
        assert events[6] == End(status="ok")

    def test_subagent_step_emits_tool_call_subagent_spawned_and_result(self) -> None:
        stream = AgyStream(10)
        active = step(
            stream,
            step_index=4,
            state="ACTIVE",
            step_type="subagent",
            tool_name="invoke_subagent",
            subagent_info={
                "subagents": [
                    {"type_name": "mz:echoer", "role": "Echoer", "initial_prompt": "say hi"}
                ]
            },
        )
        done = step(
            stream,
            step_index=4,
            state="DONE",
            step_type="subagent",
            tool_name="invoke_subagent",
            subagent_info={
                "subagents": [
                    {
                        "type_name": "mz:echoer",
                        "role": "Echoer",
                        "initial_prompt": "say hi",
                        "conversation_id": "conv-1",
                    }
                ]
            },
        )

        assert active == [
            ToolCall(
                id="step-4",
                kind="subagent",
                name="invoke_subagent",
                input={"subagent_type": "mz:echoer", "role": "Echoer", "prompt": "say hi"},
            ),
            SubagentSpawned(subagent="echoer", evidence="native"),
        ]
        assert done == [ToolResult(id="step-4", ok=True, output="conv-1")]

    def test_tool_input_normalization_and_error_detection(self) -> None:
        stream = AgyStream(10)
        shell_events = step(
            stream,
            step_index=1,
            state="DONE",
            step_type="tool",
            tool_name="run_command",
            tool_info={
                "name": "run_command",
                "parameters": {"CommandLine": "false"},
                "output": "Command exited with code 1.\n\nNo output from the command.",
            },
        )
        err_events = step(
            stream,
            step_index=2,
            state="DONE",
            step_type="tool",
            tool_name="edit_file",
            tool_info={
                "name": "edit_file",
                "parameters": {"Path": "/tmp/ws/a.py"},
                "error": {"type": "NotFound", "message": "missing target"},
            },
        )

        assert shell_events == [
            ToolCall(id="step-1", kind="shell", name="run_command", input={"command": "false"}),
            ToolResult(
                id="step-1",
                ok=False,
                output="Command exited with code 1.\n\nNo output from the command.",
            ),
        ]
        assert err_events == [
            ToolCall(
                id="step-2", kind="edit", name="edit_file", input={"file_path": "/tmp/ws/a.py"}
            ),
            ToolResult(id="step-2", ok=False, output="NotFound: missing target"),
        ]

    def test_reading_user_skill_or_shell_cat_activates_once(self) -> None:
        stream = AgyStream(10)
        user_skill = "/tmp/mzeval-trial/home/.gemini/config/skills/changelog/SKILL.md"
        first = step(
            stream,
            step_index=1,
            state="DONE",
            step_type="tool",
            tool_name="read_file",
            tool_info={"name": "read_file", "parameters": {"Path": user_skill}},
        )
        second = step(
            stream,
            step_index=2,
            state="DONE",
            step_type="tool",
            tool_name="run_command",
            tool_info={"name": "run_command", "parameters": {"CommandLine": f"cat {user_skill}"}},
        )

        assert sum(isinstance(e, SkillActivated) for e in [*first, *second]) == 1
        assert SkillActivated(skill="changelog", evidence="inferred") in first

    def test_turns_past_max_turns_end_as_ok(self) -> None:
        stream = AgyStream(1)
        first = step(
            stream,
            step_index=1,
            state="ACTIVE",
            step_type="tool",
            tool_name="run_command",
            tool_info={"name": "run_command", "parameters": {"CommandLine": "ls"}},
        )
        second = step(
            stream,
            step_index=2,
            state="ACTIVE",
            step_type="tool",
            tool_name="run_command",
            tool_info={"name": "run_command", "parameters": {"CommandLine": "pwd"}},
        )

        assert isinstance(first[0], ToolCall)
        assert second == [End(status="ok", reason="max_turns reached")]

    def test_error_result_emits_error_and_error_end(self) -> None:
        events = AgyStream(10).normalize(
            AgyLine.model_validate(
                {"event": "result", "result": {"status": "ERROR", "error": "model not found"}}
            )
        )

        assert events == [
            Error(message="model not found"),
            End(status="error", reason="model not found"),
        ]


class TestPrompt:
    def test_slash_command_names_the_skill_and_passes_arguments(self) -> None:
        prompt = agy_prompt("/notes:note pin SQLite")

        assert "Use the note skill from notes." in prompt
        assert "<skill_arguments>\npin SQLite\n</skill_arguments>" in prompt

    def test_plain_prompt_is_unchanged(self) -> None:
        assert agy_prompt("What is /etc/hosts for?") == "What is /etc/hosts for?"


class TestIsolatedEnv:
    def test_strips_antigravity_claude_and_ssh_when_dbus_is_present(self, tmp_path: Path) -> None:
        real_gemini = tmp_path / "real" / ".gemini"
        base = {
            "HOME": "/home/real",
            "PATH": f"{real_gemini / 'bin'}:/usr/bin",
            "GEMINI_HOME": str(real_gemini),
            "GEMINI_API_KEY": "k-123",
            "ANTIGRAVITY_AGENT": "1",
            "AGY_ACP_FORCE_FILE_STORAGE": "1",
            "CLAUDE_SESSION_ID": "abc",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
            "SSH_CONNECTION": "1.2.3.4 1 5.6.7.8 22",
            "SSH_CLIENT": "1.2.3.4 1 22",
        }
        home = tmp_path / "trial-home"

        env = isolated_env(base, home, real_gemini)

        assert env["HOME"] == str(home)
        assert env["PATH"] == "/usr/bin"
        assert env["GEMINI_API_KEY"] == "k-123"
        assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
        for stripped in (
            "GEMINI_HOME",
            "ANTIGRAVITY_AGENT",
            "AGY_ACP_FORCE_FILE_STORAGE",
            "CLAUDE_SESSION_ID",
            "SSH_CONNECTION",
            "SSH_CLIENT",
        ):
            assert stripped not in env

    def test_keeps_ssh_vars_when_dbus_is_absent(self, tmp_path: Path) -> None:
        base = {"PATH": "/usr/bin", "SSH_CONNECTION": "1.2.3.4 1 5.6.7.8 22"}

        env = isolated_env(base, tmp_path / "home", tmp_path / ".gemini")

        assert env["SSH_CONNECTION"] == "1.2.3.4 1 5.6.7.8 22"


class Run(Protocol):
    def __call__(
        self,
        *,
        tools: list[ToolKind] | None = None,
        model: str | None = "gemini-4-hydrogen#low",
        append_system_prompt: str | None = None,
        harness: Path | None = None,
        plugins: list[str] | None = None,
        max_turns: int = 10,
        timeout_s: int = 30,
        **env: str,
    ) -> list[Event]: ...


@pytest.fixture
def run(
    tmp_path: Path, fake_agent: Path, claude_plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> Run:
    monkeypatch.setenv("ANTIGRAVITY_AGENT", "1")
    monkeypatch.setenv("GEMINI_HOME", "/home/someone/.gemini")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def go(
        *,
        tools: list[ToolKind] | None = None,
        model: str | None = "gemini-4-hydrogen#low",
        append_system_prompt: str | None = None,
        harness: Path | None = None,
        plugins: list[str] | None = None,
        max_turns: int = 10,
        timeout_s: int = 30,
        **env: str,
    ) -> list[Event]:
        request = TrialRequest(
            trial="t1",
            prompt="/notes:note pin SQLite",
            workspace=str(workspace),
            env={
                "FAKE_FIXTURE": str(SKILL_FIRE),
                "FAKE_RECORD": str(tmp_path / "record.json"),
                "FAKE_VERSION": "1.5.27",
                **env,
            },
            plugins=[str(claude_plugin)] if plugins is None else plugins,
            tools=tools,
            model=model,
            append_system_prompt=append_system_prompt,
            harness=str(harness) if harness else None,
            limits=Limits(max_turns=max_turns, timeout_s=timeout_s),
        )
        driver = AgyDriver(tmp_path / "home", tmp_path / "raw", executable=str(fake_agent))
        store = DiskEventStore(tmp_path / "events")
        return asyncio.run(TrialRunner("local", "r1", driver, store, []).run(request, {}))

    return go


def recorded(tmp_path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((tmp_path / "record.json").read_text())
    return data


class TestAgyDriver:
    def test_runs_in_isolated_home_passes_flags_stdin_and_installs_plugin(
        self, run: Run, tmp_path: Path
    ) -> None:
        events = run(tools=["skill"], append_system_prompt="Be concise.")

        rec = recorded(tmp_path)
        assert rec["argv"] == [
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--sandbox",
            "--model",
            "gemini-4-hydrogen",
            "--effort",
            "low",
        ]
        stdin_obj = json.loads(rec["stdin"])
        assert stdin_obj["event"] == "user"
        assert "Use the note skill from notes." in stdin_obj["message"]["content"]
        assert rec["env"]["HOME"] == str(tmp_path / "home")
        assert "ANTIGRAVITY_AGENT" not in rec["env"]
        assert "GEMINI_HOME" not in rec["env"]
        cfg = tmp_path / "home" / ".gemini" / "config"
        assert (cfg / "plugins" / "notes" / "plugin.json").is_file()
        assert (cfg / "AGENTS.md").read_text() == "Be concise.\n"
        payloads = [e.payload for e in events]
        assert SkillActivated(skill="probe-skill", evidence="inferred") in payloads
        note = "agy offers its own tools; [skill] is not enforced"
        assert Log(level="info", text=note) in payloads
        assert payloads[-1] == End(status="ok")

    def test_reads_captured_hook_log_into_events(self, run: Run, tmp_path: Path) -> None:
        raw = tmp_path / "raw"
        raw.mkdir(parents=True)
        (raw / "hooks.jsonl").write_text(
            json.dumps({"event": "PostToolUse", "stdout": "lint ok\n"}) + "\n"
        )

        events = run()

        assert HookFired(event="PostToolUse", output="lint ok\n") in [e.payload for e in events]

    def test_nonzero_exit_without_result_emits_error(self, run: Run, tmp_path: Path) -> None:
        empty = tmp_path / "empty.jsonl"
        empty.write_text("")

        events = run(FAKE_FIXTURE=str(empty), FAKE_EXIT="1")

        payloads = [e.payload for e in events]
        assert Error(message="agy exited with code 1; see stderr.log") in payloads
        assert isinstance(payloads[-1], End)
        assert payloads[-1].status == "error"

    def test_plugin_without_manifest_ends_before_starting_agy(
        self, run: Run, tmp_path: Path
    ) -> None:
        broken = tmp_path / "broken"
        broken.mkdir()

        events = run(plugins=[str(broken)])

        assert not (tmp_path / "record.json").exists()
        assert events[-1].payload == End(status="error", reason="plugin install failed")

    def test_cancel_kills_hanging_process_after_grace(
        self, run: Run, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(process, "CANCEL_GRACE_S", 0.2)
        started = time.monotonic()

        events = run(timeout_s=1, FAKE_MODE="hang")

        assert time.monotonic() - started < 5
        assert events[-1].payload == End(status="timeout", reason="no end after timeout_s 1")
