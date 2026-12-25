# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verify the ticket a merged PR cites, at merge time (OMN-21146).

``node_dod_verify`` subscribes to the merge event as well as to its start
command. One merged PR that cites a ticket in, that ticket's verification out,
through the same :class:`HandlerDodVerify` run a start command gets, so its
verdict lands on the node's terminal topic and in the verdict projection without
waiting for the scheduled closeout sweep to reach the ticket.

A merge that cites no ticket, or a value that is not a ticket identifier, yields
None and publishes nothing. The verification run id is derived from the merge
event id, so a redelivered merge asks for the same run and the verdict
projection upserts it instead of storing a second one. The hosted audience is
the one a runtime-issued verification carries, as for a delegation's (OMN-19514):
a runtime verifier never runs local Done-gate commands.

The result carries the merged PR number only when this run proves it (OMN-28177):
a verified, non-dry run for this event, started no earlier than the merge, whose product contract was read
from the merged repository at the one commit the event id names
(:func:`pr_merged_event_id`). The payload carries no revision of its own, so an
event with any other id, such as a random one, supplies no number.

The run is bounded as a whole (OMN-26310): see
:mod:`omnimarket.nodes.node_dod_verify.services.dispatch_budget`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.events.github import ModelPrMergedEvent, pr_merged_event_id
from omnimarket.models.delegation.delegation_ticket_id import ticket_id_refusal
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    ModelDodVerifyState,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    dispatch_budget,
    on_merge_budget_s,
)

VERIFY_ON_MERGE_NAMESPACE = "onex:omnimarket:dod-verify-on-merge:"


class ProtocolDodVerifier(Protocol):
    """The verification a start command gets."""

    def handle(self, payload: ModelDodVerifyStartCommand) -> ModelDodVerifyState: ...


class _TypedDodVerify:
    """HandlerDodVerify's typed entry, narrowed to the typed result."""

    def __init__(self) -> None:
        self._handler = HandlerDodVerify()

    def handle(self, payload: ModelDodVerifyStartCommand) -> ModelDodVerifyState:
        state = self._handler.handle(payload)
        if not isinstance(state, ModelDodVerifyState):
            raise TypeError(f"dod_verify returned {type(state).__name__}")
        return state


def _proven_pr_number(
    merged: ModelPrMergedEvent,
    command: ModelDodVerifyStartCommand,
    state: ModelDodVerifyState,
) -> int | None:
    """The merge's PR number when ``state`` is this run's verdict on that commit."""
    revision = state.contract_commit_sha
    try:
        merged_at = datetime.fromisoformat(merged.merged_at)
    except ValueError:
        return None
    if (
        state.status is not EnumDodVerifyStatus.VERIFIED
        or state.dry_run
        or state.correlation_id != command.correlation_id
        or state.ticket_id != command.ticket_id
        or merged_at.tzinfo is None
        or state.started_at < merged_at
        or state.contract_source is not EnumDodContractSource.PRODUCT_REPOSITORY
        or state.contract_repository != merged.repo
        or revision is None
    ):
        return None
    named = pr_merged_event_id(merged.repo, merged.pr_number, revision)
    return merged.pr_number if merged.event_id == str(named) else None


class HandlerDodVerifyOnMerge:
    """Turn a merged PR that cites a ticket into that ticket's verification."""

    def __init__(self, *, verifier: ProtocolDodVerifier | None = None) -> None:
        self._verifier = verifier if verifier is not None else _TypedDodVerify()

    def handle(self, merged: ModelPrMergedEvent) -> ModelDodVerifyState | None:
        ticket_id = merged.ticket.strip()
        if not ticket_id or ticket_id_refusal(ticket_id) is not None:
            return None
        command = ModelDodVerifyStartCommand(
            ticket_id=ticket_id,
            correlation_id=uuid5(
                NAMESPACE_URL, f"{VERIFY_ON_MERGE_NAMESPACE}{merged.event_id}"
            ),
            execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        )
        # OMN-26310: the dispatch deadline is 600 s and the verification's own
        # calls were each bounded but not their sum (810 to 948 s measured). A
        # check the budget cannot cover is deferred with a typed cause, never
        # passed.
        with dispatch_budget(on_merge_budget_s()):
            state = self._verifier.handle(command)
        # Always set, so a number the result already carried never passes through.
        return state.model_copy(
            update={"merged_pr_number": _proven_pr_number(merged, command, state)}
        )


__all__: list[str] = [
    "VERIFY_ON_MERGE_NAMESPACE",
    "HandlerDodVerifyOnMerge",
    "ProtocolDodVerifier",
]
