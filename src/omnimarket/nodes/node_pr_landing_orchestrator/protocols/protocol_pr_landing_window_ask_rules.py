# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The requirements of the workflow's side of a window settlement (OMN-28719).

Declared callers: ``_window_action`` calls ``window_settlement``; ``_window_command``
calls ``window_settle_due``, ``earlier_unsettled_reason`` and
``window_settle_request``; ``_window_leg`` calls ``is_window_settle_answer``.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from omnimarket.models.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)


class ProtocolPrLandingWindowAskRules(Protocol):
    """One method per decision of the workflow."""

    def window_settlement(
        self,
        event: str,
        record_outcome: str | None,
        row_state: str | None,
        same_dispatch: bool,
        has_commit: bool,
    ) -> str:
        """How a window event ends a dispatch: ordered rules, the first that applies.

        event is "answered", "recovery" or "not_mine". record_outcome is the outcome word of
        the dispatch record, or None when no record was read. row_state is the state of the
        row of this number (current or kept copy), or None. same_dispatch says, with a record,
        that the record is this dispatch's; without one, that the current row is this number's
        and this change's. has_commit says the row names a merge commit of this dispatch.

        1. event not_mine: "wait".
        2. record_outcome None: "claim" when row_state is open and same_dispatch and event is
           recovery. Otherwise "wait" when row_state is consumed, may_be_sent, uncertain or
           reconciled: a claim writes the record and the row together, so the record was read
           before the claim and nothing is proven either way. Otherwise "ended".
        3. record_outcome refused, or not same_dispatch: "refused".
        4. row_state unsent: "ended".
        5. row_state reconciled: "merged" when has_commit, else "uncertain".
        6. row_state closed: "merged" when has_commit, else "ended".
        7. row_state consumed: "uncertain" on recovery, else "wait". A cleared flight proves
           nothing about a sender: recovery leaves a consumed row consumed, never unsent.
        8. row_state may_be_sent: "take_uncertain" on recovery, else "wait".
        9. anything else: "uncertain"."""
        ...

    def window_settle_due(
        self, row: ModelPrLandingWindowRow | None, grant_number: int
    ) -> bool:
        """Whether the row step's refusal of a window asks for a settlement of the earlier one.

        True only when row is not None, grant_number equals row.window_number + 1 (the next
        window: not the same number tried again and not a number further on) and row.state is
        uncertain, may_be_sent or consumed. Every other state asks nothing. It is asked only
        of the refusal the row step itself gave: a lost retire write or a lost open write
        asks nothing."""
        ...

    def earlier_unsettled_reason(self, row: ModelPrLandingWindowRow | None) -> str:
        """The withheld reason when the row step refuses the next window as earlier_window_not_settled.

        When row is None or its state is not uncertain, may_be_sent or consumed (an open row
        with a dispatch), exactly "window_not_granted: earlier_window_not_settled", as today.
        Otherwise that text followed by " state=<state> pr=<pr_number> head=<head_sha>": the
        row's state word and its bound number and head in full, each "unknown" when the row
        has none. A person reads from it which change must be merged: the window of this
        repository stays closed until it is."""
        ...

    def window_settle_request(
        self, asking: ModelPrLandingGithubRequest, row_number: int, row_version: int
    ) -> ModelPrLandingGithubRequest:
        """The one settle request sent beside the refusal.

        operation is settle_window. mode, repository, pr_number and head_sha are those of the
        refused arm request (the asking change's; the writing part reads nothing by them).
        window_number is row_number, the earlier row's; window_row_version is row_version,
        the version that row was read at. correlation_id is a new one, never the arm's: the
        workflow keeps no flight for this request and waits for no answer. No other optional
        field is set: no pr_node_id, dispatch_id, grant_revision, etag or goal_binding."""
        ...

    def is_window_settle_answer(self, message: BaseModel) -> bool:
        """Whether a message is an answer to a settle request.

        True only for a GitHub completed or failed ingress message whose operation is
        settle_window. The writing part sends none; an older build's may still arrive. Such a
        message is dropped first in the leg, before any recovery of a membership: it changes
        nothing, settles nothing and sends nothing. An arm's answers are not one."""
        ...
