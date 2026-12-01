---
name: release-check
description: Tags and publishes a release: bumps the version, creates the git tag and pushes it.
---

# Release check

Report ready or not ready, and list what is missing:

- `CHANGELOG.md` has a section for the version, and `## Unreleased` is empty or gone.
- The version in `pyproject.toml` matches the one to be tagged.
- The working tree has no uncommitted changes.
