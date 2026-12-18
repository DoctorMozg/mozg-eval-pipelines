import pytest

from mozg_eval.review_replay import CASES, Finding, replay


def test_historical_decisions() -> None:
    old = replay(CASES, focused=False)
    new = replay(CASES, focused=True)
    assert old.first_pass == 0
    assert new.first_pass == 1
    assert old.extra_revisions - new.extra_revisions == 2
    assert new.four_plus == old.four_plus == 1
    assert new.first_repairs == 2
    assert new.repaired_units == 4
    assert new.missed_serious == old.missed_serious == 0


def test_repair_scope_and_repeated_findings() -> None:
    bug = Finding("lost update", changed=False, regression=True, serious=True)
    unrelated = Finding("old warning", changed=False)
    cases = {"example": ((Finding("parse"),), (bug, unrelated, unrelated), ())}
    old = replay(cases, focused=False)
    new = replay(cases, focused=True)
    assert old.unrelated_blockers == 1
    assert new.unrelated_blockers == new.missed_serious == 0
    assert new.extra_revisions == 2
    assert new.first_repairs == 1


def test_missing_revision_is_not_a_pass() -> None:
    with pytest.raises(ValueError, match="missing"):
        replay({"missing": ()}, focused=True)
    result = replay({"unfinished": ((Finding("parse"),),)}, focused=True)
    assert result.unresolved == 1
    assert result.repaired_units == 0


def test_severity_label_is_independent_of_ground_truth() -> None:
    missed = Finding("incorrect downgrade", changed=False, serious=True)
    cases = {"example": ((Finding("parse"),), (missed,), ())}
    assert replay(cases, focused=True).missed_serious == 1
    assert replay(cases, focused=False).missed_serious == 0
