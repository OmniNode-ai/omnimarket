# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choose the tickets a run reads from the hourly list of our open tickets (OMN-28333).

``choose_tickets`` is pure. A ticket is left out only for a fact the list already shows and the closer always holds
on; a state or an assignee can be older on the list than on the ticket, so the live read judges those. Whether a
requirement can be judged is the closer's own reader's answer, and which children hold is the closeout rules'.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from omnimarket.handlers.linear_snapshot_file import (
    SnapshotUnreadError,
    newest_snapshot,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.closer_guard_facts import (
    ModelCloserChild,
    ModelCloserGuardFacts,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
    carried_holds,
)
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshot,
    ModelSnapshotIssue,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    read_stored,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_criteria import (
    parse_criteria,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumFalsifierKind,
    EnumLeftOutReason,
    ModelSprintCloserSettings,
    ModelTicketChoice,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

SETTING_ID = "node_sprint_closer_effect"
# The code of the closeout rules' hold on a ticket with a child that is not finished.
_OPEN_CHILDREN_HOLD = "children:open"


def in_read_order(ticket_ids: list[str], numbers: Mapping[str, int]) -> list[str]:
    """A ticket never read comes first, then the one read longest ago."""
    return sorted(ticket_ids, key=lambda i: numbers.get(i, 0))


def _has_merged_change(issue: ModelSnapshotIssue) -> bool:
    # None is a part the list did not read, never "has none": the closer's own merge reader decides.
    return issue.attachments is None or any(
        a.source_type == "github" and a.metadata.get("status") == "merged"
        for a in issue.attachments
    )


def _has_open_child(
    issue: ModelSnapshotIssue, listed: Mapping[str, ModelSnapshotIssue]
) -> bool:
    """A child on the list is open; one that is not on it is left to the live read."""
    facts = ModelCloserGuardFacts(
        children=tuple(
            ModelCloserChild(ticket_id=c, state_type=listed[c].status_type)
            for c in issue.children or ()
            if c in listed
        )
    )
    return any(h.code == _OPEN_CHILDREN_HOLD for h in carried_holds(facts, None, False))


def _left_out(
    issue: ModelSnapshotIssue, listed: Mapping[str, ModelSnapshotIssue]
) -> EnumLeftOutReason | None:
    if not _has_merged_change(issue):
        return EnumLeftOutReason.NO_MERGED_CHANGE
    labels, _ticked = parse_criteria(issue.description)
    if not labels:
        return EnumLeftOutReason.NO_LABELLED_REQUIREMENT
    kinds = {f.label: f.kind for f in parse_falsifiers(issue.description)}
    undetermined = EnumFalsifierKind.UNDETERMINED
    # Any kind the reader can tell apart from "undetermined" is judged, a kind it learns later included.
    if any(kinds.get(label, undetermined) == undetermined for label in labels):
        return EnumLeftOutReason.REQUIREMENT_NOT_JUDGEABLE
    if _has_open_child(issue, listed):
        return EnumLeftOutReason.OPEN_CHILDREN
    return None


def choose_tickets(
    snapshot: ModelLinearSnapshot, read_numbers: Mapping[str, int]
) -> ModelTicketChoice:
    """The list and the read order in; the chosen tickets and the counts of the others by reason out."""
    listed = {issue.id: issue for issue in snapshot.issues}
    chosen: list[str] = []
    left_out: Counter[EnumLeftOutReason] = Counter()
    for ticket_id, issue in sorted(listed.items()):
        reason = _left_out(issue, listed)
        if reason is None:
            chosen.append(ticket_id)
        else:
            left_out[reason] += 1
    return ModelTicketChoice(
        ticket_ids=tuple(in_read_order(chosen, read_numbers)),
        listed=len(listed),
        left_out=dict(left_out),
    )


def read_ticket_list(
    folder: Path,
    *,
    store: ProtocolOverlayStore | None = None,
    now: datetime | None = None,
) -> tuple[ModelLinearSnapshot, datetime]:
    """The newest list of ``folder`` and when it was written; raises :class:`SnapshotUnreadError` with the reason."""
    now = datetime.now(UTC) if now is None else now
    settings = read_stored(
        SETTING_ID,
        ModelSprintCloserSettings,
        partial(load_store_setting, SETTING_ID, ModelSprintCloserSettings),
        store,
        now=now,
    )
    if settings is None:
        raise SnapshotUnreadError(
            f"the stored ticket_list_max_age_s ({SETTING_ID}) was not read"
        )
    path = newest_snapshot((folder,), now, settings.ticket_list_max_age_s)
    try:
        written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        snapshot = ModelLinearSnapshot.model_validate_json(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise SnapshotUnreadError(
            f"{path.name} unparseable ({type(exc).__name__})"
        ) from exc
    return snapshot, written
