"""Replay sanitized review findings through two blocking policies offline."""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Finding:
    defect: str
    changed: bool = True
    regression: bool = False
    duplication: bool = False
    critical: bool = False
    serious: bool = False


type History = tuple[tuple[Finding, ...], ...]

_ELISION = Finding("elision triggers warning")
_PATH = Finding("missing path warning suppressed", regression=True, serious=True)
_SETUP = Finding("duplicated fixture setup", duplication=True)
_STREAM = Finding("stream masking incomplete", critical=True, serious=True)
CASES: dict[str, History] = {
    "Weft": (
        (_ELISION,),
        (_ELISION,),
        (_PATH, _ELISION),
        (_PATH, _ELISION),
        (_PATH,),
        (_PATH,),
        (_PATH,),
        (_PATH,),
        (_PATH,),
        (_SETUP,),
        (),
    ),
    "Orno": ((_STREAM,), (_STREAM,), ()),
    "Mozg System": ((Finding("concurrent duplicate returns server error", serious=True),), ()),
    "Artivideo rollback": (
        (Finding("rollback alias bypass", critical=True, serious=True),),
        (),
    ),
    "Artivideo fixtures": ((_SETUP,), ()),
}


@dataclass
class Metrics:
    units: int
    first_pass: int = 0
    extra_revisions: int = 0
    four_plus: int = 0
    repaired_units: int = 0
    first_repairs: int = 0
    unrelated_blockers: int = 0
    missed_serious: int = 0
    unresolved: int = 0


def replay(cases: Mapping[str, History], *, focused: bool) -> Metrics:
    """Stop at first acceptance. Count a defect once per unit and revision."""
    result = Metrics(units=len(cases))
    for name, revisions in cases.items():
        if not revisions:
            raise ValueError(f"missing review history for {name}")
        previous: set[str] = set()
        for index, findings in enumerate(revisions):
            blockers: set[str] = set()
            unrelated: set[str] = set()
            for item in findings:
                carry = item.defect in previous
                outside = index > 0 and not (item.changed or item.regression or carry)
                if outside and not item.critical:
                    unrelated.add(item.defect)
                if (
                    not focused
                    or carry
                    or item.regression
                    or item.critical
                    or (item.changed and not item.duplication)
                ):
                    blockers.add(item.defect)
            result.unrelated_blockers += len(unrelated & blockers)
            result.missed_serious += len({f.defect for f in findings if f.serious} - blockers)
            if index == 0:
                result.first_pass += int(not blockers)
            else:
                result.extra_revisions += 1
                result.four_plus += int(index == 3)
                if index == 1:
                    result.repaired_units += 1
                    result.first_repairs += int(previous.isdisjoint(f.defect for f in findings))
            previous = blockers
            if not blockers:
                break
        else:
            result.unresolved += 1
    return result


if __name__ == "__main__":
    for label, focused in (("legacy", False), ("focused", True)):
        print(json.dumps({"policy": label, **asdict(replay(CASES, focused=focused))}))
