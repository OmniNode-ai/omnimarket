# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed bus binding state and decision (OMN-20275)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumBusBinding(StrEnum):
    DURABLE = "durable"
    INMEMORY = "inmemory"


class EnumBusBindingState(StrEnum):
    """The states of the binding FSM declared in node_bus_binding_reducer/contract.yaml."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    RECOVERING = "recovering"


class ModelBusBindingOrder(BaseModel):
    """The lane's ordered fallback as the overlay declares it: durable first, then these."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    fallback: tuple[EnumBusBinding, ...] = Field(min_length=1)


class ModelBusBindingDecision(BaseModel):
    """Which binding one command used, the state it left the FSM in, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    binding: EnumBusBinding
    state: EnumBusBindingState
    prior_state: EnumBusBindingState
    reason: str
    observed_at: datetime
    pending_outbox: int = 0

    @property
    def degraded(self) -> bool:
        """True when the durable bus failed its health read and this command fell back."""
        return self.state is EnumBusBindingState.DEGRADED

    def tick_line(self) -> str:
        """The one line a tick prints naming the binding in use."""
        return (
            f"bus-binding lane={self.lane} binding={self.binding.value} "
            f"state={self.state.value} pending_outbox={self.pending_outbox}"
            + (f" reason={self.reason}" if self.reason else "")
        )

    def status_cell(self) -> str:
        """The cell a STATUS row carries so the fallback is visible on the ledger."""
        return f"bus_binding={self.binding.value} bus_state={self.state.value}"


class ModelBusBindingTickEvidence(BaseModel):
    """What a recorded tick line and its broker error say about one binding (the evidence side of the decision)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    binding: EnumBusBinding
    state: EnumBusBindingState
    pending_outbox: int = Field(ge=0)
    missing_topics: tuple[str, ...] = ()


class ModelBusBindingResolution(BaseModel):
    """What the exception actor did with one case: resolved in code, or emitted to the exception queue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cls: str
    resolved: bool
    how: str
    emitted: str


class ModelBusBindingSettlementPolicy(BaseModel):
    """How the bus binding settles its exception rows, as node_bus_binding_reducer/contract.yaml declares it.

    ``alarm_scope`` ``episode``: a degraded command emits one row per outage episode, and no other while that
    episode is open, whoever closed the row. ``settle_on_healthy_read``: the classes whose open rows the
    exception actor settles on a healthy durable command with an empty outbox (OMN-21959).
    ``provisioning_command``: what a machine with no lane identity runs; the binding reports that loss once per
    machine as a failing health item naming it, and writes no exception row (OMN-27122).
    ``repair_lane_classes``: the classes whose rows carry ``repair_lane_ticket`` and ``repair_lane_repo`` and the
    configured runner, so a second occurrence starts the class's repair lane (OMN-27505).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm_scope: str = Field(pattern="^(episode|command)$")
    settle_on_healthy_read: tuple[str, ...] = ()
    provisioning_command: str = ""
    repair_lane_classes: tuple[str, ...] = ()
    repair_lane_ticket: str = ""
    repair_lane_repo: str = ""


class ModelBusBindingRecoveryEvent(BaseModel):
    """A binding that healed on its own: the reads it took and what the outbox replay did (OMN-27122)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    observed_at: datetime
    attempts: int = Field(ge=1)
    replayed: int = Field(ge=0)
    duplicates: int = Field(ge=0)
    refused: int = Field(ge=0)
    remaining: int = Field(ge=0)
