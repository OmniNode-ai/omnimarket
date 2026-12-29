# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the Concord relay reads, keeps between passes and reports (OMN-17427).

The relay joins one agent's Concord inbox to the agent message topic. Every name it uses comes from
the ``concord_relay`` block of the node contract, overridden by the file ``--settings`` names.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Final, cast

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

_BOUNDS = cast(
    "dict[str, int]",
    lay_contract_section_under(
        "node_agent_message_client_effect", "concord_relay_bounds", {}
    ),
)

#: Concord drops a pull receiver that has not drained for this long, so a pass must come sooner.
CONCORD_PULL_LEASE_SECONDS: Final[int] = _BOUNDS["pull_lease_seconds"]
#: The posted message (quoted text plus header) must fit Concord's 16384-character content bound.
MAX_POSTED_TEXT_CHARS: Final[int] = _BOUNDS["max_posted_text_chars"]
#: The most topic messages one pass reads, the client read's own upper bound.
CONCORD_READ_LIMIT: Final[int] = _BOUNDS["read_limit"]
#: The window the per-direction message rate is counted over.
CONCORD_RATE_WINDOW_HOURS: Final[int] = _BOUNDS["rate_window_hours"]


class ModelConcordRelayConfig(BaseModel):
    """The relay's settings; no field has a default here, the contract declares each one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    concord_command: tuple[str, ...] = Field(min_length=1)
    concord_agent_id: str
    concord_agent_kind: str = Field(min_length=1)
    bus_sender: str
    bus_recipient: str
    thread: str
    bus_lane: str
    platform: str
    peer_label: str = Field(min_length=1, max_length=40)
    recipient_allowlist: tuple[str, ...]
    interval_seconds: float = Field(gt=0, lt=CONCORD_PULL_LEASE_SECONDS)
    command_timeout_seconds: float = Field(gt=0)
    max_message_chars: int = Field(ge=1, le=MAX_POSTED_TEXT_CHARS)
    max_messages_per_hour: int = Field(ge=1)
    lookback_seconds: int = Field(ge=0)
    inbox_window: int = Field(ge=1)
    state_file: str


class ModelConcordMessage(BaseModel):
    """One Concord message, as ``concord messages --json`` returns it (only the fields the relay uses)."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    message_id: str = Field(alias="messageId", min_length=1)
    sender_agent_id: str = Field(alias="senderAgentId", min_length=1)
    recipient_agent_id: str = Field(alias="recipientAgentId", min_length=1)
    reply_to_message_id: str | None = Field(default=None, alias="replyToMessageId")
    content: str
    status: str


class EnumConcordRelayRefusal(StrEnum):
    NO_RECIPIENT = "no_recipient"
    OFF_ALLOWLIST = "off_allowlist"
    TOO_LONG = "too_long"
    RATE_LIMITED = "rate_limited"


class EnumConcordRelayDirection(StrEnum):
    TO_BUS = "to_bus"
    TO_CONCORD = "to_concord"


class ModelConcordRelayRefusal(BaseModel):
    """One message the relay will never carry: its id and why, never its text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    direction: EnumConcordRelayDirection
    message_id: str
    reason: EnumConcordRelayRefusal


class ModelConcordRelayState(BaseModel):
    """The durable position and the dedup keys, so a restart relays nothing twice.

    Concord to topic is keyed by the Concord message id (``sent_to_bus``). Topic to Concord is keyed
    by the bus message id (``handled_bus``, with its send time, pruned once the read can no longer
    return it) and read from ``bus_since``, which starts at ``started_at``, never passes the relay's
    clock, and moves back only when a saved value is ahead of that clock. While it is moving back,
    ``handled_bus`` also holds the old position under a reserved key: older code can load that, and
    could not load a field it does not know.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    started_at: datetime | None = None
    bus_since: datetime | None = None
    handled_bus: dict[str, datetime] = Field(default_factory=dict)
    sent_to_bus: tuple[str, ...] = ()
    sent_to_bus_at: tuple[datetime, ...] = ()
    posted_at: tuple[datetime, ...] = ()
    refused_total: int = Field(default=0, ge=0)


class ModelConcordRelayReport(BaseModel):
    """What one pass did, and the state the next pass starts from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    idle: str = Field(
        default="", description="Why the pass did nothing, e.g. empty_allowlist."
    )
    to_bus: tuple[str, ...] = Field(
        default=(), description="Bus event ids, one per Concord message sent."
    )
    to_concord: tuple[str, ...] = Field(
        default=(), description="Bus message ids posted into Concord."
    )
    refused: tuple[ModelConcordRelayRefusal, ...] = ()
    waiting_recipients: tuple[str, ...] = Field(
        default=(),
        description="Bus message ids whose allowlisted recipient Concord does not hold yet; retried.",
    )
    skipped_senders: int = Field(
        default=0, description="Topic messages from anyone but the bus recipient."
    )
    held_to_bus: int = Field(
        default=0,
        description="Concord messages the hourly limit holds in Concord; sent by a later pass.",
    )
    unverified: int = 0
    rejections: int = 0
    refused_total: int = 0
    state: ModelConcordRelayState


class ModelConcordRelayRequest(BaseModel):
    """One relay pass: the config and the state the previous pass left."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: ModelConcordRelayConfig
    state: ModelConcordRelayState = Field(default_factory=ModelConcordRelayState)


__all__: list[str] = [
    "CONCORD_PULL_LEASE_SECONDS",
    "CONCORD_RATE_WINDOW_HOURS",
    "CONCORD_READ_LIMIT",
    "MAX_POSTED_TEXT_CHARS",
    "EnumConcordRelayDirection",
    "EnumConcordRelayRefusal",
    "ModelConcordMessage",
    "ModelConcordRelayConfig",
    "ModelConcordRelayRefusal",
    "ModelConcordRelayReport",
    "ModelConcordRelayRequest",
    "ModelConcordRelayState",
]
