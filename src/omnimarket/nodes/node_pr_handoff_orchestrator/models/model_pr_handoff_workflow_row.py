# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The state_io row of one PR in the handoff workflow (OMN-20636)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.events.pr_state import ModelPrStateEmitRequest
from omnimarket.models.model_code_graph_lookup import ModelCodeGraphLookupCommand
from omnimarket.models.pr_handoff import (
    EnumPrHandoffState,
    ModelPrHandoffAccepted,
    ModelPrHandoffDecision,
    ModelPrHandoffFailed,
    ModelPrHandoffHandedOff,
    ModelPrHandoffLedgerAppendCommand,
    ModelPrHandoffRequested,
)

# How many answered request ids a row remembers, so a replayed request that
# already has its terminal is dropped instead of starting again.
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact import (
    ModelPrHandoffImpact,
)

ANSWERED_MEMORY = 64


class ModelPrHandoffEpisode(BaseModel):
    """One request's run through the FSM; the row keeps the newest one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: ModelPrHandoffRequested
    state: EnumPrHandoffState
    deadline_at: Annotated[datetime, AwareDatetime] | None = None
    last_decision: ModelPrHandoffDecision | None = None
    ledger_request_id: UUID | None = None
    rows: str | None = None
    impact: ModelPrHandoffImpact | None = Field(
        default=None,
        description="The impact step's asks and answers (OMN-21877); None when no lookups were sent.",
    )
    impact_table: str | None = Field(
        default=None,
        description="The table rendered at ready, from the answers then held.",
    )
    append_attempts: int = Field(default=0, ge=0)
    append_abandoned: bool = Field(
        default=False,
        description="The runtime gave the append in flight up; the next request ends it.",
    )


class ModelPrHandoffWorkflowRow(BaseModel):
    """Keyed ``handoff_key`` (repo#n): the newest observation and the newest episode.

    The observation is folded whether or not a request is live, so a request
    for a PR the watcher already saw is decided in its own leg; an older
    observation never replaces a newer one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    handoff_key: str = Field(..., min_length=3)
    observation: ModelPrStateEmitRequest | None = None
    episode: ModelPrHandoffEpisode | None = None
    answered: tuple[str, ...] = Field(
        default=(),
        description="Correlation ids of the newest requests that already have their terminal.",
    )
    last_message_key: str | None = Field(
        default=None,
        description="The message the last leg consumed; a redelivery of it re-emits last_emitted.",
    )
    last_emitted: tuple[
        ModelPrHandoffAccepted
        | ModelPrHandoffHandedOff
        | ModelPrHandoffFailed
        | ModelPrHandoffLedgerAppendCommand
        | ModelCodeGraphLookupCommand,
        ...,
    ] = Field(
        default=(),
        description=(
            "What the last leg emitted. Until the rows are durable with an outbox "
            "(OMN-20638), a publish lost after the row was written is recovered by "
            "the message's redelivery, which re-emits these."
        ),
    )


__all__: list[str] = [
    "ANSWERED_MEMORY",
    "ModelPrHandoffEpisode",
    "ModelPrHandoffWorkflowRow",
]
