"""Hidden tests: kept beside the case, outside the workspace, so the agent never sees them."""

from stats import median

assert median([4, 1, 3, 2]) == 2.5
assert median([5, 1, 3]) == 3
assert median([7.0]) == 7.0
