import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from mozg_eval.runner import diff as diff_module
from mozg_eval.runner.diff import WorkspaceDiffer


def git(workspace: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=workspace, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace as a fixture leaves it: one committed file, one ignored, one untracked."""
    ws = tmp_path / "ws"
    ws.mkdir()
    git(ws, "init", "-q", ".")
    (ws / ".gitignore").write_text("build/\n")
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(ws, "add", ".")
    git(ws, "-c", "user.name=f", "-c", "user.email=f@x", "commit", "-qm", "fixture")
    (ws / "notes.txt").write_text("untracked by the fixture\n")
    return ws


@pytest.fixture
def differ(workspace: Path, tmp_path: Path) -> WorkspaceDiffer:
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    differ = WorkspaceDiffer(workspace, index_dir)
    asyncio.run(differ.mark_base())
    return differ


class TestWorkspaceDiffer:
    def test_patch_holds_only_what_changed_after_the_base(
        self, differ: WorkspaceDiffer, workspace: Path
    ) -> None:
        (workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (workspace / "test_calc.py").write_text("assert True\n")
        (workspace / "build").mkdir()
        (workspace / "build" / "out.bin").write_text("ignored")

        result = asyncio.run(differ.diff())

        assert result is not None
        assert "-    return a - b\n+    return a + b" in result.patch
        assert "+++ b/test_calc.py" in result.patch
        assert "notes.txt" not in result.patch
        assert "build/" not in result.patch
        assert not result.truncated

    def test_agent_sees_no_commit_and_nothing_staged(
        self, differ: WorkspaceDiffer, workspace: Path
    ) -> None:
        (workspace / "calc.py").write_text("changed\n")

        asyncio.run(differ.diff())

        assert git(workspace, "log", "--oneline").count("\n") == 1
        assert git(workspace, "diff", "--cached", "--name-only") == ""

    def test_agents_own_commit_still_shows_in_the_patch(
        self, differ: WorkspaceDiffer, workspace: Path
    ) -> None:
        (workspace / "calc.py").write_text("committed by the agent\n")
        git(workspace, "-c", "user.name=a", "-c", "user.email=a@x", "commit", "-qam", "fix")

        result = asyncio.run(differ.diff())

        assert result is not None
        assert "+committed by the agent" in result.patch

    def test_long_patch_is_cut_and_marked(
        self, differ: WorkspaceDiffer, workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(diff_module, "MAX_PATCH_CHARS", 50)
        (workspace / "calc.py").write_text("x = 1\n" * 100)

        result = asyncio.run(differ.diff())

        assert result is not None
        assert (len(result.patch), result.truncated) == (50, True)

    def test_removed_git_dir_gives_no_diff(self, differ: WorkspaceDiffer, workspace: Path) -> None:
        shutil.rmtree(workspace / ".git")

        assert asyncio.run(differ.diff()) is None
