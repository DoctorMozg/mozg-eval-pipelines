import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEMO = Path(__file__).parents[1] / "examples" / "demo" / "skill-misroute"


@pytest.fixture(scope="module")
def replay() -> subprocess.CompletedProcess[str]:
    """One replayed demo run, shared: it spawns mzeval twice."""
    return subprocess.run(
        [str(DEMO / "run.sh")], capture_output=True, text=True, check=False, timeout=300
    )


class TestMisrouteDemo:
    def test_broken_plugin_fails_the_near_miss_and_the_fix_passes(
        self, replay: subprocess.CompletedProcess[str]
    ) -> None:
        assert replay.returncode == 0, replay.stderr
        before, after = replay.stdout.split("== 3.")
        assert before.count("FAIL release-near-miss") == 3
        assert "skills: changelog-entry" in before.split("FAIL release-near-miss")[1]
        assert "exit code 1" in before
        assert after.count("PASS release-near-miss") == 3
        assert after.count("PASS changelog-fire") == 3
        assert "exit code 0" in after
        assert "release-near-miss: " in after
        assert "delta +1.00" in after

    def test_edited_plugin_has_no_recording(self, tmp_path: Path) -> None:
        plugin = tmp_path / "plugin"
        shutil.copytree(DEMO / "plugin", plugin)
        skill = plugin / "skills" / "release-check" / "SKILL.md"
        skill.write_text(skill.read_text() + "\nOne more line.\n")
        result = subprocess.run(
            [str(DEMO / "stand_in_claude.py"), "-p", f"--plugin-dir={plugin}"],
            input="Can I tag 1.4.0 today, or is the changelog still missing something?",
            capture_output=True,
            text=True,
            check=False,
            env=os.environ | {"MZDEMO_STATE": str(tmp_path)},
        )
        assert result.returncode == 3
        assert "no recording for key" in result.stderr
        assert result.stdout == ""
