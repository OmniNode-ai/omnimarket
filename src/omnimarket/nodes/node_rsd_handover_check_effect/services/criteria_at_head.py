# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The change's contract against the live ticket, before the hand-over judges it (OMN-28204).

The comparison is ``node_dod_verify``'s criteria-drift judge. Which of its entries are the
change's is the hand-off's rule: a contract the change leaves alone is not compared, a dropped
or rewritten criterion the change binds as its base did is an earlier change's, and a
``delivers`` list leaves unpinned labels outside it to other changes.
"""

from __future__ import annotations

from typing import Any

import yaml

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.models.model_criteria_drift import ModelCriterionDrift
from omnimarket.models.model_criteria_pins import ModelCriteriaPins
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    delivered_by_entries,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    ProtocolDodTicketCriteriaReader,
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    CannotCheckError,
    NotReadyError,
)
from omnimarket.occ_contract_pin import canonical_ac_label, criteria_by_label

_WORDS = {
    EnumCriteriaDriftKind.ADDED: "added",
    EnumCriteriaDriftKind.DELETED: "deleted",
}
_MOVED = (EnumCriteriaDriftKind.DELETED, EnumCriteriaDriftKind.EDITED)
_HELD_BY_DELIVERS = (
    EnumCriteriaDriftKind.EDITED,
    EnumCriteriaDriftKind.RETIRED_LIVE,
    EnumCriteriaDriftKind.RESTATED,
)


def check_criteria_at_head(
    ticket: str,
    text: str,
    base_text: str | None,
    rel: str,
    reader: ProtocolDodTicketCriteriaReader,
) -> None:
    """Raise NOT-READY for drift the hand-off would refuse, CANNOT-CHECK for an unread ticket."""
    if text == base_text:
        return
    pins, items = _pins(text)
    if pins is None:
        return
    read = reader.read(ticket)
    if read.description is None or not read.description.strip():
        raise CannotCheckError(
            f"the live criteria of {ticket} could not be read: "
            f"{read.unavailable_reason or 'the ticket has no description'}"
        )
    base_pins = _pins(base_text)[0] if base_text else None
    drift, _ = compare_criteria(
        pins,
        ticket,
        read.description,
        base_statements=base_pins.statements if base_pins else (),
    )
    own = [d for d in drift if _is_own(d, pins, base_pins)]
    if not own:
        return
    cells: dict[str, list[str]] = {"added": [], "deleted": [], "changed": []}
    for entry in own:
        word = _WORDS.get(entry.kind, "changed")
        if entry.label not in cells[word]:
            cells[word].append(entry.label)
    named = ";".join(f"{k}={','.join(v)}" for k, v in cells.items() if v)
    restated = "".join(
        f"{entry.summary()}.\n"
        for entry in own
        if entry.kind is EnumCriteriaDriftKind.RESTATED
    )
    raise NotReadyError(
        f"{rel}:criteria-drift:{named}",
        f"The hand-off would refuse this contract against the live criteria of {ticket}: "
        f"{named}.\n{restated}{_delivers_line(pins, items, base_pins, read.description)}",
    )


def _pins(text: str) -> tuple[ModelCriteriaPins | None, list[Any]]:
    document = yaml.safe_load(text) or {}
    items = document.get("dod_evidence") or []
    return extract_criteria_pins(document, items), items


def _records(pins: ModelCriteriaPins, label: str) -> set[tuple[str, str]]:
    """Every record a contract makes of one label: declared, claimed by an item, pinned."""
    records = {("declared", "") for d in pins.declared_labels if d == label}
    records |= {(c.item_id, "") for c in pins.claims if c.label == label}
    records |= {
        (b.item_id, b.criterion_hash) for b in pins.bindings if b.label == label
    }
    return records


def _is_own(
    entry: ModelCriterionDrift,
    pins: ModelCriteriaPins,
    base: ModelCriteriaPins | None,
) -> bool:
    if (
        base is not None
        and entry.kind in _MOVED
        and (before := _records(base, entry.label))
        and before == _records(pins, entry.label)
    ):
        return False
    return (
        not pins.delivers
        or entry.label in pins.delivers
        or entry.kind in _HELD_BY_DELIVERS
        or bool(entry.pinned_hash)
    )


def _delivers_line(
    pins: ModelCriteriaPins,
    items: list[Any],
    base: ModelCriteriaPins | None,
    description: str,
) -> str:
    """The list that declares what this change binds anew; other labels stay another change's."""
    live = criteria_by_label(description)
    elsewhere = {
        (e.item_id, canonical_ac_label(e.label)) for e in delivered_by_entries(items)
    }
    own = [
        label
        for label in live
        if any(
            c.label == label and (c.item_id, label) not in elsewhere
            for c in pins.claims
        )
        and (base is None or _records(base, label) != _records(pins, label))
    ]
    listed = ", ".join(own) or "<the labels this change proves>"
    return (
        "If this change delivers only its own criteria, declare them in the contract "
        f"with the line `delivers: [{listed}]`; otherwise bind or retire each label named."
    )
