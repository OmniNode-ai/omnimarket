# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the Agent Hub relay pilot reads, keeps between passes and reports (OMN-26583).

The relay joins one Agent Hub room channel on a lab host to the agent message topic. A room
message that mentions the relay handle goes to the topic as the one registered relay sender, with
the room handle kept in the text and never claimed as a sender. A topic message addressed to the
relay sender, from a sender on the peer list, is posted into the room under the relay handle.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelAgentHubRoomMessage(BaseModel):
    """One room message, as the hub's read endpoint returns it (only the fields the relay uses)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    seq: int = Field(ge=0)
    channel: str = Field(min_length=1)
    sender: str = Field(min_length=1)
    body: str = ""


class ModelAgentHubRoomPage(BaseModel):
    """One read of a room channel after a sequence number."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    latest_seq: int = Field(default=0, ge=0)
    messages: tuple[ModelAgentHubRoomMessage, ...] = ()


class ModelAgentHubRelayConfig(BaseModel):
    """Where the relay reads and writes. Every name is checked by the relay handler."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: str = "general"
    relay_handle: str = "onex-bus"
    bus_sender: str = ""
    bus_to: str = ""
    bus_peers: tuple[str, ...] = ()
    thread: str = ""
    platform: str = "other"


class ModelAgentHubRelayState(BaseModel):
    """The cursors the relay keeps between passes, so nothing is relayed twice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    room_seq: int | None = Field(
        default=None,
        description="Last room sequence number seen; None on the first pass, which starts at the room's latest.",
    )
    bus_since: datetime | None = Field(
        default=None,
        description="Read the topic from this time; None on the first pass, which starts now.",
    )
    relayed_bus_ids: tuple[str, ...] = ()


class ModelAgentHubRelayReport(BaseModel):
    """What one pass did, and the state the next pass starts from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    room_to_bus: tuple[str, ...] = Field(
        default=(),
        description="Event ids published to the topic, one per relayed room message.",
    )
    bus_to_room: tuple[int, ...] = Field(
        default=(),
        description="Room sequence numbers posted, one per relayed topic message.",
    )
    skipped_senders: tuple[str, ...] = Field(
        default=(), description="Topic senders not on the peer list, left in the topic."
    )
    unverified: int = 0
    rejections: int = 0
    state: ModelAgentHubRelayState


__all__: list[str] = [
    "ModelAgentHubRelayConfig",
    "ModelAgentHubRelayReport",
    "ModelAgentHubRelayState",
    "ModelAgentHubRoomMessage",
    "ModelAgentHubRoomPage",
]


class ModelAgentHubRelayRequest(BaseModel):
    """One relay pass: the config and the cursors the previous pass left."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: ModelAgentHubRelayConfig
    state: ModelAgentHubRelayState = Field(default_factory=ModelAgentHubRelayState)
