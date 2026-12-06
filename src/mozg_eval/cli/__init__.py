"""The mzeval command line; importing a command module registers its commands on the app."""

from mozg_eval.cli import cases, judging, results, run
from mozg_eval.cli.app import app

__all__ = ["app", "cases", "judging", "results", "run"]
