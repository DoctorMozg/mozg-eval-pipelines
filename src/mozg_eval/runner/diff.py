"""The workspace's git patch from its post-fixture state, invisible to the agent under test."""

import asyncio
import logging
import os
from pathlib import Path

from mozg_eval.events.models import WorkspaceDiff

log = logging.getLogger(__name__)

# Large enough for a real fix with its tests, small enough to fit a judge's context.
MAX_PATCH_CHARS = 200_000


class GitError(RuntimeError):
    pass


class WorkspaceDiffer:
    """Records trees through a private index, so the agent sees no commit, ref or staged file."""

    def __init__(self, workspace: Path, index_dir: Path) -> None:
        self.workspace = workspace
        self.index_dir = index_dir
        self.base: str | None = None

    async def mark_base(self) -> None:
        self.base = await self._tree("base")

    async def diff(self) -> WorkspaceDiff | None:
        """None when git can't read the workspace any more, as after the agent removed .git."""
        if self.base is None:
            raise ValueError("mark_base must run before diff")
        try:
            after = await self._tree("after")
            patch = await self._git("diff", "--no-color", "--no-ext-diff", self.base, after)
        except GitError as exc:
            log.warning("no workspace diff for %s: %s", self.workspace, exc)
            return None
        if len(patch) > MAX_PATCH_CHARS:
            return WorkspaceDiff(patch=patch[:MAX_PATCH_CHARS], truncated=True)
        return WorkspaceDiff(patch=patch)

    async def _tree(self, name: str) -> str:
        # `add -A` honours .gitignore, so build output and vendored deps stay out of the patch.
        index = {"GIT_INDEX_FILE": str(self.index_dir / f"{name}.index")}
        await self._git("add", "-A", ".", env=index)
        return (await self._git("write-tree", env=index)).strip()

    async def _git(self, *args: str, env: dict[str, str] | None = None) -> str:
        process = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=self.workspace,
            # The ceiling keeps git from adopting a repo above the workspace once .git is gone.
            env=os.environ | {"GIT_CEILING_DIRECTORIES": str(self.workspace.parent)} | (env or {}),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        if process.returncode != 0:
            raise GitError(f"git {args[0]} exited with {process.returncode}: {err.decode()}")
        return out.decode(errors="replace")
