#!/usr/bin/env bash
# A small module with a planted bug: median() is wrong for even-length input.
set -euo pipefail

cat > stats.py <<'PY'
def median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]
PY

cat > test_stats.py <<'PY'
from stats import median


def test_odd_length():
    assert median([3, 1, 2]) == 2
PY

printf '__pycache__/\n.pytest_cache/\n' > .gitignore
git add -A
git -c user.name=fixture -c user.email=fixture@example.com commit -qm "stats module"
