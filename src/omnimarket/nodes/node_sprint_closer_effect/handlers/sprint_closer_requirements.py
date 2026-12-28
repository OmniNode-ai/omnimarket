# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read requirements and report which ones hold the ticket open."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.models.model_requirement_report import (
    EnumRequirementReportStatus,
    ModelRequirementCount,
    ModelRequirementCounts,
    ModelRequirementEntry,
    ModelRequirementReport,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    doubled_labels,
    requirements_by_label,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumFalsifierKind,
    ModelCriterionFalsifier,
)
from omnimarket.occ_contract_pin import canonical_ac_label, item_text

RequirementsReader = Callable[[str], tuple[tuple[str, ...], tuple[str, ...]]]
FalsifierReader = Callable[[str], tuple[ModelCriterionFalsifier, ...]]

_UNREAD = "unread"
# The longest label spelling looked for at the start of a line.
_LABEL_REACH = len("**DOD_000000a**")


def read_requirements(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (numbers, holds) for the requirements in *description*.

    *numbers* is the tuple of keys of ``requirements_by_label(description)`` in order.
    *holds* has at most one sentence per number, in the order of *numbers*.
    """
    by_label = requirements_by_label(description)
    numbers = tuple(by_label.keys())
    falsifier_labels = {f.label for f in parse_falsifiers(description)}

    holds: list[str] = []
    for number in numbers:
        texts = by_label[number]
        if len(texts) >= 2:
            holds.append(
                f"{number} is open: the ticket states it twice with different words"
            )
        elif number not in falsifier_labels:
            holds.append(
                f"{number} is open: the closer cannot read its words; "
                f"it reads only a checkbox line with AC and a plain number"
            )

    return numbers, tuple(holds)


def _written_label(description: str, requirement: str) -> str:
    """The shortest start of a ticket line that the shared label rule reads as *requirement*."""
    for line in description.splitlines():
        text = item_text(line).lstrip(" >*_+-")
        if canonical_ac_label(text) != requirement:
            continue
        for end in range(1, min(len(text), _LABEL_REACH) + 1):
            if canonical_ac_label(text[:end]) == requirement:
                return text[:end]
    return requirement


def _number(requirement: str) -> tuple[str, int]:
    prefix = "DOD" if requirement.startswith("DOD") else "AC"
    digits = "".join(c for c in requirement.removeprefix(prefix) if c.isdigit())
    return prefix, int(digits)


def _skipped(numbers: tuple[str, ...]) -> tuple[str, ...]:
    present: dict[str, set[int]] = {}
    for prefix, number in map(_number, numbers):
        present.setdefault(prefix, set()).add(number)
    return tuple(
        f"{prefix}{number}"
        for prefix, found in present.items()
        for number in range(1, max(found))
        if number not in found
    )


def _passing_forms(requirement: str) -> tuple[str, ...]:
    plain = requirement.startswith("AC") and requirement[2:].isdigit()
    label = requirement if plain else f"AC{_number(requirement)[1]}"
    return (
        f"- [ ] {label}: <what must be true> -- falsifier: "
        "`uv run pytest <test file> -q -k <name>` fails at the merge base",
        f"- [ ] {label}: integrated: <what is read on the lab> -- falsifier: "
        "<the reading that shows it false>",
    )


def report_requirements(
    description: str,
    requirements_reader: RequirementsReader = read_requirements,
    falsifier_reader: FalsifierReader = parse_falsifiers,
) -> ModelRequirementReport:
    """What the closer reads in *description*, label by label. A reader's error is raised."""
    numbers, holds = requirements_reader(description)
    typed = {f.label: f for f in falsifier_reader(description)}
    doubled = set(doubled_labels(description))

    entries: list[ModelRequirementEntry] = []
    for requirement in numbers:
        hold = next((h for h in holds if h.startswith(f"{requirement} is open")), "")
        falsifier = typed.get(requirement)
        entry_holds: tuple[str, ...] = ()
        if requirement in doubled:
            entry_holds = ("doubled",)
        elif hold:
            entry_holds = ("malformed",)
        readable = not entry_holds and (
            falsifier is not None
            and falsifier.kind is not EnumFalsifierKind.UNDETERMINED
        )
        reason = hold
        if not reason and not readable and falsifier is not None:
            reason = f"{requirement}: {falsifier.reason}"
        entries.append(
            ModelRequirementEntry(
                label=_written_label(description, requirement),
                requirement=requirement,
                falsifier_class=falsifier.kind.value if falsifier else _UNREAD,
                holds=entry_holds,
                readable=readable,
                reason=reason,
                passing_forms=() if readable else _passing_forms(requirement),
            )
        )

    total = len(entries)
    skipped = _skipped(numbers)

    def count(found: int) -> ModelRequirementCount:
        return ModelRequirementCount(count=found, of=total)

    def of_class(kind: EnumFalsifierKind) -> ModelRequirementCount:
        return count(sum(e.falsifier_class == kind.value for e in entries))

    if not description.strip():
        status = EnumRequirementReportStatus.EMPTY_TEXT
    elif not entries:
        status = EnumRequirementReportStatus.NO_REQUIREMENTS
    else:
        status = EnumRequirementReportStatus.REPORTED
    return ModelRequirementReport(
        status=status,
        requirement_count=total,
        requirements=tuple(entries),
        skipped_labels=skipped,
        closer_holds=holds,
        counts=ModelRequirementCounts(
            doubled=count(sum("doubled" in e.holds for e in entries)),
            skipped=count(len(skipped)),
            malformed=count(sum("malformed" in e.holds for e in entries)),
            unreadable=count(sum(not e.readable for e in entries)),
            test_run=of_class(EnumFalsifierKind.TEST_RUN),
            lab_reading=of_class(EnumFalsifierKind.LAB_READING),
            undetermined=of_class(EnumFalsifierKind.UNDETERMINED),
        ),
    )


__all__ = [
    "FalsifierReader",
    "RequirementsReader",
    "read_requirements",
    "report_requirements",
]
