# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three local checks of one recorded contract (OMN-28584). Observation only.

The label rules and the binding rules are Core's, called here and not written again.
"""

from __future__ import annotations

from omnibase_core.enums.ticket.enum_dod_check_type import EnumDodCheckType
from omnibase_core.models.ticket.model_contract_delivered_by import AC_LABEL_RE
from omnibase_core.models.ticket.model_contract_dod_item import (
    BINDS_AC_CHECK_TYPES,
    BINDS_AC_LABEL_RE,
    is_integration_check_type,
)
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    EnumLocalCheck,
    EnumLocalCode,
    ModelLocalCheckResult,
    ModelLocalFinding,
    ModelLocalItem,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_parse import (
    ModelLocalEvidence,
    ModelLocalHeader,
    UnreadableError,
    load_document,
    read_evidence,
    read_header,
)


class _CoreLabelRule(ModelTicketContract):
    """Core's own normalisation has no public name; a subclass may call it."""

    @classmethod
    def normalise(cls, label: str) -> str:
        return cls._normalize_criterion_label(label)


# Prefix case, separator and leading zeros of a bare label; else stripped lower case.
normalise = _CoreLabelRule.normalise


def readable(label: str) -> bool:
    """False for a label whose number is too long for the interpreter to read."""
    try:
        normalise(label)
    except ValueError:
        return False
    return True


def scope_codes(delivers: tuple[str, ...] | None) -> set[EnumLocalCode]:
    if not delivers:
        return {EnumLocalCode.LIVE_SCOPE_UNKNOWN}
    codes: set[EnumLocalCode] = set()
    seen: set[str] = set()
    for entry in delivers:
        label = entry.strip()
        if AC_LABEL_RE.match(label) is None or not readable(label):
            codes.add(EnumLocalCode.BAD_LABEL)
        else:
            value = normalise(label)
            if value in seen:
                codes.add(EnumLocalCode.DUPLICATE_SCOPE)
            seen.add(value)
    if (
        EnumLocalCode.BAD_LABEL not in codes
        and EnumLocalCode.DUPLICATE_SCOPE not in codes
    ):
        return {EnumLocalCode.DISTINCT_SCOPE}
    return codes


def evidence_codes(
    header: ModelLocalHeader, evidence: ModelLocalEvidence
) -> set[EnumLocalCode]:
    codes: set[EnumLocalCode] = set()
    for item in evidence.items:
        if item.binds_ac is not None:
            for entry in item.binds_ac:
                if BINDS_AC_LABEL_RE.match(entry) is None or not readable(entry):
                    codes.add(EnumLocalCode.BAD_BIND_LABEL)
            for t in item.check_types:
                if EnumDodCheckType(t) not in BINDS_AC_CHECK_TYPES:
                    codes.add(EnumLocalCode.FORBIDDEN_BIND_KIND)
        for label in item.delivered_by:
            if AC_LABEL_RE.match(label.strip()) is None or not readable(label.strip()):
                codes.add(EnumLocalCode.BAD_CARRY_LABEL)
    if (
        scope_codes(header.delivers) == {EnumLocalCode.DISTINCT_SCOPE}
        and EnumLocalCode.BAD_BIND_LABEL not in codes
        and EnumLocalCode.BAD_CARRY_LABEL not in codes
    ):
        delivers = header.delivers or ()
        wanted = {normalise(d.strip()) for d in delivers}
        referenced: set[str] = set()
        for item in evidence.items:
            for x in item.binds_ac or ():
                referenced.add(normalise(x))
            for y in item.delivered_by:
                referenced.add(normalise(y.strip()))
        if wanted - referenced:
            codes.add(EnumLocalCode.UNBOUND)
        else:
            codes.add(EnumLocalCode.ALL_REFERENCED)
    else:
        codes.add(EnumLocalCode.COVERAGE_UNKNOWN)
    if header.version >= (1, 1, 0):
        if not evidence.items:
            codes.add(EnumLocalCode.NO_ITEMS)
        if any(not criterion.integrated_stated for criterion in evidence.criteria):
            codes.add(EnumLocalCode.INTEGRATED_FLAG_MISSING)
        if not evidence.code_only:
            integrated_ids = {
                normalise(criterion.id)
                for criterion in evidence.criteria
                if criterion.integrated and readable(criterion.id)
            }
            linked = False
            for item in evidence.items:
                if item.binds_ac is None:
                    continue
                bound = {normalise(x) for x in item.binds_ac if readable(x)}
                if bound & integrated_ids and any(
                    is_integration_check_type(EnumDodCheckType(t))
                    for t in item.check_types
                ):
                    linked = True
                    break
            if linked:
                codes.add(EnumLocalCode.INTEGRATION_LINK)
            else:
                codes.add(EnumLocalCode.NO_INTEGRATION_LINK)
    return codes


def _finding(check: EnumLocalCheck, codes: set[EnumLocalCode]) -> ModelLocalFinding:
    return ModelLocalFinding(check=check, codes=tuple(sorted(codes)))


def check_local(record: ModelRsdRecordedContract) -> ModelLocalCheckResult:
    """The three findings of one record. Each check is reported on its own."""
    scope = {EnumLocalCode.UNREADABLE}
    coverage = {EnumLocalCode.UNREADABLE}
    items: tuple[ModelLocalItem, ...] = ()
    try:
        document = load_document(record)
        header = read_header(document)
        if header.ticket_id != record.expected_ticket:
            scope = {EnumLocalCode.ID_MISMATCH}
        else:
            scope = scope_codes(header.delivers)
            evidence = read_evidence(document)
            items = evidence.items
            coverage = evidence_codes(header, evidence)
    except UnreadableError:
        # What was already judged stands; what was not stays UNREADABLE.
        pass
    return ModelLocalCheckResult(
        path=record.path,
        commit=record.commit,
        sha256=record.sha256,
        items=items,
        findings=(
            _finding(EnumLocalCheck.LOCAL_SCOPE, scope),
            _finding(EnumLocalCheck.LOCAL_EVIDENCE, coverage),
            _finding(EnumLocalCheck.BASE_CONTROL, {EnumLocalCode.REPLAY_UNAVAILABLE}),
        ),
    )
