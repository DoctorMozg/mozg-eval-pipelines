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

Divide `first_pass` and `four_plus` by `units`. `extra_revisions` counts all visits after the initial review. Exhausted histories without acceptance count as `unresolved`.

`repaired_units` counts units that reached a first repair. `first_repairs` counts those that cleared **all** original blockers on that repair, even if a new issue appeared. The legacy policy scored 3/5 and the focused policy 2/4. The focused policy accepted Artivideo fixtures immediately, so both scored 2/4 on the four units that reached repair under both policies.

`unrelated_blockers` counts blockers outside the repair. If any report for the same defect marks it as changed, a regression or critical, or if the defect carried over from the previous review, it cannot count as unrelated. `missed_serious` counts defects labeled serious that the policy let through. Both metrics count each defect once per visited revision.

Deferring duplication saved both visits, one in Weft and one in Artivideo fixtures. No historical finding has `changed=False`, so these cases cannot show the effect of narrowing repair scope. A zero cannot rule out unrecorded defects. This small, deliberately difficult sample isn't a production acceptance rate.
