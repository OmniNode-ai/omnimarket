# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choose the tickets a run reads from the hourly list of our open tickets (OMN-28333).

The handler is pure. A ticket is left out only for a fact the list already shows and the closer always holds on; a
state or an assignee can be older on the list than on the ticket, so the live read judges those. Whether a
requirement can be judged is the closer's own reader's answer, and which children hold is the closeout rules'.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from omnimarket.models.closer_guard_facts import (
    ModelCloserChild,
    ModelCloserGuardFacts,
)
from omnimarket.models.model_linear_snapshot import ModelSnapshotIssue
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_carried_rules import (
    carried_holds,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
    read_requirements,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumFalsifierKind,
    EnumLeftOutReason,
    ModelTicketChoice,
    ModelTicketChoiceRequest,
)

# The code of the closeout rules' hold on a ticket with a child that is not finished.
_OPEN_CHILDREN_HOLD = "children:open"


class HandlerSprintCloserTicketChoice:
    """The list and the read order in; the chosen tickets and the counts of the others by reason out."""

    def handle(self, request: ModelTicketChoiceRequest) -> ModelTicketChoice:
        issues = request.snapshot.issues
        listed = {issue.id: issue for issue in issues}
        chosen: list[str] = []
        left_out: Counter[EnumLeftOutReason] = Counter()
        for issue in sorted(issues, key=lambda i: i.id):
            reason = self._left_out(issue, listed)
            if reason is None:
                chosen.append(issue.id)
            else:
                left_out[reason] += 1
        # A ticket never read (number zero) comes first, then the one read longest ago.
        numbers = request.read_numbers
        return ModelTicketChoice(
            ticket_ids=tuple(sorted(chosen, key=lambda i: numbers.get(i, 0))),
            listed=len(issues),
            left_out=dict(left_out),
        )

    def _left_out(
        self, issue: ModelSnapshotIssue, listed: Mapping[str, ModelSnapshotIssue]
    ) -> EnumLeftOutReason | None:
        if not self._has_merged_change(issue):
            return EnumLeftOutReason.NO_MERGED_CHANGE
        labels, holds = read_requirements(issue.description)
        if not labels:
            return EnumLeftOutReason.NO_LABELLED_REQUIREMENT
        kinds = {f.label: f.kind for f in parse_falsifiers(issue.description)}
        undetermined = EnumFalsifierKind.UNDETERMINED
        # Any kind the reader can tell apart from "undetermined" is judged, a kind it learns later included.
        if holds or any(
            kinds.get(label, undetermined) == undetermined for label in labels
        ):
            return EnumLeftOutReason.REQUIREMENT_NOT_JUDGEABLE
        if self._has_open_child(issue, listed):
            return EnumLeftOutReason.OPEN_CHILDREN
        return None

    def _has_merged_change(self, issue: ModelSnapshotIssue) -> bool:
        # None is a part the list did not read, never "has none": the closer's own merge reader decides.
        return issue.attachments is None or any(
            a.source_type == "github" and a.metadata.get("status") == "merged"
            for a in issue.attachments
        )

    def _has_open_child(
        self, issue: ModelSnapshotIssue, listed: Mapping[str, ModelSnapshotIssue]
    ) -> bool:
        """A child on the list is open; one that is not on it is left to the live read."""
        facts = ModelCloserGuardFacts(
            children=tuple(
                ModelCloserChild(ticket_id=c, state_type=listed[c].status_type)
                for c in issue.children or ()
                if c in listed
            )
        )
        return any(
            h.code == _OPEN_CHILDREN_HOLD for h in carried_holds(facts, None, False)
        )
