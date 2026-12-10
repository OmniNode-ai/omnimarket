# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""``delivered_by``: a contract binds a live criterion as delivered by another change (OMN-26934).

A ticket whose criteria span repositories has one slice per repository, and the
criteria-drift check refuses a slice's contract unless every live criterion of
the ticket is bound in it. A ``dod_evidence`` item may therefore carry::

    delivered_by:
      - label: AC2
        change: OmniNode-ai/omnimarket#7371

The entry claims the criterion (so the drift check and the unbound-criteria rule
count it as bound) without proving it: the proof is the other change's own
contract. The Done write refuses the ticket while the named change is not merged
(``unmerged_changes``). An entry whose ``change`` is not ``[owner/]repo#n`` or
whose ``label`` is empty binds nothing, so the criterion stays unbound.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

__all__ = [
    "DELIVERED_BY_KEY",
    "DELIVERS_KEY",
    "ChangeMergeReader",
    "DeliveredBy",
    "contract_delivers",
    "delivered_by_entries",
    "parse_change",
    "unmerged_changes",
]

DELIVERED_BY_KEY = "delivered_by"
DELIVERS_KEY = "delivers"

_CHANGE = re.compile(r"^(?:[A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+#[1-9][0-9]*$")

#: ``True`` merged, ``False`` open or closed unmerged, ``None`` unreadable (refuses).
ChangeMergeReader = Callable[[str], bool | None]


class DeliveredBy(NamedTuple):
    item_id: str
    label: str
    change: str


def contract_delivers(contract: Mapping[str, Any]) -> tuple[str, ...]:
    """The criterion labels the contract's own ``delivers`` field names (OMN-26963).

    ``delivers`` is the optional tuple on omnibase_core ``ModelTicketContract``
    (OMN-26961): the acceptance-criterion labels this change delivers. Empty or
    absent means the change delivers every live criterion of its ticket, so the
    result is ``()`` and nothing narrows. A value that is not a list, and entries
    that are not non-empty strings, name nothing: a malformed field never
    narrows the check. Labels are returned as written, in order, without
    duplicates.
    """
    raw = contract.get(DELIVERS_KEY)
    if not isinstance(raw, list | tuple):
        return ()
    labels = (
        entry.strip() for entry in raw if isinstance(entry, str) and entry.strip()
    )
    return tuple(dict.fromkeys(labels))


def parse_change(raw: object) -> str | None:
    """The change reference ``[owner/]repo#n`` as written, or None when malformed."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return text if _CHANGE.match(text) else None


def delivered_by_entries(dod_items: Sequence[Any]) -> tuple[DeliveredBy, ...]:
    """Every well-formed ``delivered_by`` entry of the items, in contract order."""
    entries: list[DeliveredBy] = []
    for index, item in enumerate(dod_items):
        if not isinstance(item, Mapping):
            continue
        item_id = str(item.get("id") or f"dod_evidence[{index}]")
        records = item.get(DELIVERED_BY_KEY)
        for record in records if isinstance(records, list) else ():
            if not isinstance(record, Mapping):
                continue
            label = record.get("label")
            change = parse_change(record.get("change"))
            if isinstance(label, str) and label.strip() and change:
                entries.append(DeliveredBy(item_id, label.strip(), change))
    return tuple(entries)


def unmerged_changes(
    entries: Sequence[DeliveredBy], read_merged: ChangeMergeReader | None
) -> tuple[tuple[DeliveredBy, str], ...]:
    """Each entry whose change is not merged, with why. No reader refuses every one."""
    out: list[tuple[DeliveredBy, str]] = []
    state: dict[str, bool | None] = {}
    for entry in entries:
        if read_merged is None:
            out.append((entry, "no merge reader was supplied"))
            continue
        if entry.change not in state:
            state[entry.change] = read_merged(entry.change)
        merged = state[entry.change]
        if merged is None:
            out.append((entry, "its merge state is unreadable"))
        elif not merged:
            out.append((entry, "it is not merged"))
    return tuple(out)
