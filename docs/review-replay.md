# Replay review decisions

Run `uv run --frozen python -m mozg_eval.review_replay` offline. Each JSON line reports one policy on the same sanitized findings, stopping at the first accepted revision per unit.

The legacy policy blocks every candidate in these traces. The focused policy carries open defects forward, keeps regressions and critical findings blocking, and defers ordinary duplication and unrelated findings outside the repair. These are simplified decision rules. The replay measures triage only. It cannot estimate how different prompts would change implementations or which defects a reviewer would discover.

## Case selection

Each tuple represents one reviewed revision. Repeated IDs identify variants of the same broken behavior. Empty tuples mean no remaining blockers. The numbers below refer to local review groups, with no repository contents or session logs required.

- Weft path diagnostics, groups 2, 4, 6, 9, 10, 13, 15, 18–21. Stop at the first accepted snapshot before later invalidation.
- Orno stream masking, groups 11, 13 and 14. The last disposition accepted the repair.
- Mozg System concurrent duplicate handling, groups 51 and 54.
- Artivideo fixture duplication, groups 7 and 8, and rollback through a home directory alias, groups 29 and 30.

## Reading the counts

Divide `first_pass` and `four_plus` by `units`. `extra_revisions` counts all visits after the initial review. Divide `first_repairs` by `repaired_units` to measure original blockers closed on the first observed repair, even if a new issue appears. Exhausted histories without acceptance count as `unresolved`.

`unrelated_blockers` counts new ordinary blockers outside repair changes. `missed_serious` compares decisions with independently assigned serious labels on visited revisions. Both count unique defects per revision. A zero cannot rule out unrecorded defects. This small, deliberately difficult sample isn't a production acceptance rate.
