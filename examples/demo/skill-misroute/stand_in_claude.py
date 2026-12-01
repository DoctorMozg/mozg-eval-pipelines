#!/usr/bin/env python3
"""Stands in for `claude` in the misroute demo: replays recorded sessions, or records new ones.

A recording is keyed by the prompt plus every SKILL.md of the loaded plugins, so the broken
and the fixed plugin replay different sessions and an edited plugin has no recording at all.
MZDEMO_MODE=replay (default) or record; record runs the real CLI at MZDEMO_CLAUDE.
MZDEMO_STATE counts trials per key, so the n-th trial of a run replays the n-th recording.
"""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

RECORDINGS = Path(__file__).resolve().parent / "recordings"
RECORDED_VERSION = "2.1.332 (Claude Code)"
# mzeval names each trial dir mzeval-<random>; the CLI prints it, and the login expiry, in places.
TEMP_DIR = re.compile(r"mzeval-[a-z0-9_]{8}")
CREDENTIAL = re.compile(r'"credential_expires_at": ?"[^"]*"')
PLUGIN_FLAG = "--plugin-dir="


class Session:
    def __init__(self, argv: list[str], prompt: str) -> None:
        self.argv = argv
        self.prompt = prompt
        self.plugins = [
            Path(a.removeprefix(PLUGIN_FLAG)) for a in argv if a.startswith(PLUGIN_FLAG)
        ]

    def key(self) -> str:
        digest = hashlib.sha256(self.prompt.encode())
        for plugin in self.plugins:
            for skill in sorted(plugin.glob("skills/*/SKILL.md")):
                digest.update(skill.relative_to(plugin).as_posix().encode())
                digest.update(skill.read_bytes())
        return digest.hexdigest()[:12]

    def scrub(self, text: str) -> str:
        """Swap machine-specific paths and the login expiry for fixed values before saving."""
        for plugin in self.plugins:
            text = text.replace(str(plugin), "/demo/plugin")
        text = TEMP_DIR.sub("mzeval", text)
        return CREDENTIAL.sub('"credential_expires_at":null', text)


def next_index(key: str) -> int:
    counter = Path(os.environ["MZDEMO_STATE"]) / f"{key}.count"
    index = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(index))
    return index


def replay(session: Session) -> int:
    key = session.key()
    takes = sorted(RECORDINGS.glob(f"{key}-*.jsonl"))
    if not takes:
        print(
            f"stand_in_claude: no recording for key {key}; the prompt or a SKILL.md changed "
            "since recording. Run the demo with --live, or --record to refresh recordings.",
            file=sys.stderr,
        )
        return 3
    take = takes[(next_index(key) - 1) % len(takes)]
    sys.stdout.write(take.read_text())
    exit_file = take.with_suffix(".exit")
    return int(exit_file.read_text()) if exit_file.exists() else 0


def record(session: Session) -> int:
    real = os.environ["MZDEMO_CLAUDE"]
    result = subprocess.run(
        [real, *session.argv], input=session.prompt, capture_output=True, text=True, check=False
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    key = session.key()
    take = RECORDINGS / f"{key}-{next_index(key)}.jsonl"
    take.write_text(session.scrub(result.stdout))
    # Claude exits 1 when it stops at max_turns; the driver grades that, so replay it too.
    if result.returncode != 0:
        take.with_suffix(".exit").write_text(f"{result.returncode}\n")
    return result.returncode


def main() -> int:
    mode = os.environ.get("MZDEMO_MODE", "replay")
    if sys.argv[1:] == ["--version"]:
        if mode == "record":
            return subprocess.run(
                [os.environ["MZDEMO_CLAUDE"], "--version"], check=False
            ).returncode
        print(RECORDED_VERSION)
        return 0
    session = Session(sys.argv[1:], sys.stdin.read())
    if mode == "record":
        return record(session)
    if mode == "replay":
        return replay(session)
    print(
        f"stand_in_claude: unknown MZDEMO_MODE {mode!r}, expected replay or record", file=sys.stderr
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
