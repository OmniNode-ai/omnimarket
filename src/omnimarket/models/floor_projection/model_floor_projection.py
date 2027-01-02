# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A floor input as a bus projection: the envelope a producer publishes and the bundle the floor reads (OMN-23391).

The floor used to read each of these inputs from a file that one producer on one machine kept current. When that
producer stalled the file froze, and every row that read it showed a wrong answer. A projection carries the time the
producer itself stood by the data (``as_of``), the reader keeps that time, and the floor judges it against the
projection's own bound: a projection older than its bound reads unknown, never as the last value it held.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from omnimarket.models.floor_projection.model_publish_size import (
    DEFAULT_SIZE_WARNING_SHARE,
    SizeWarningShare,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelFloorProjectionEnvelope(_Frozen):
    """One publication of one projection: the payload and the time its producer stood by it."""

    projection_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    as_of: datetime
    producer: str = Field(min_length=1)
    payload: dict[str, JsonValue]
    # OMN-26167: set only on a part of a publication too large for one record; left out of the dump otherwise,
    # so a publication that fits keeps its bytes.
    batch_id: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    chunk_index: int | None = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )
    chunk_total: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    # OMN-26167: set only on a change record, whose payload holds the changed and removed rows: the digest of the
    # payload it applies to, the digest of the payload it makes, and its number since the last full copy.
    follows: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    state: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    change_seq: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def _a_change_names_what_it_follows(self) -> ModelFloorProjectionEnvelope:
        named = (self.follows, self.state, self.change_seq)
        if all(value is None for value in named):
            return self
        if any(value is None for value in named) or self.batch_id is not None:
            raise ValueError(
                "a change carries follows, state and change_seq, and is not a part"
            )
        return self

    @model_validator(mode="after")
    def _a_part_names_its_batch(self) -> ModelFloorProjectionEnvelope:
        named = (self.batch_id, self.chunk_index, self.chunk_total)
        if all(value is None for value in named):
            return self
        if self.chunk_index is None or self.chunk_total is None or not self.batch_id:
            raise ValueError("a part carries batch_id, chunk_index and chunk_total")
        if self.chunk_index >= self.chunk_total:
            raise ValueError("chunk_index is below chunk_total")
        return self

    @model_validator(mode="after")
    def _as_of_names_its_zone(self) -> ModelFloorProjectionEnvelope:
        if self.as_of.tzinfo is None:
            raise ValueError("as_of carries its time zone; a bare time cannot be aged")
        return self


class ModelFloorProjectionSpec(_Frozen):
    """One projection the floor reads: the snapshot topic it is on and how old it may be."""

    topic: str = Field(min_length=1)
    max_age_s: int = Field(gt=0)


class ModelFloorProjectionReadOverlay(_Frozen):
    """Overlay of the reader: the bus it reads, the limit on one read, and the projections the floor takes."""

    bus: Literal["kafka", "inmemory"]
    bus_lane: str | None = None
    # A broker named directly, when this deployment's bus is not on a declared lane; it wins over bus_lane.
    kafka_bootstrap: str | None = None
    read_window_s: float = Field(
        gt=0,
        description="The limit on one topic's read. A read ends when it reaches the end the topic had when it began.",
    )
    projections: dict[str, ModelFloorProjectionSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _kafka_names_its_broker(self) -> ModelFloorProjectionReadOverlay:
        if self.bus == "kafka" and not (self.bus_lane or self.kafka_bootstrap):
            raise ValueError("the kafka bus needs a bus_lane or a kafka_bootstrap")
        return self


class ModelFloorProjectionEntry(_Frozen):
    """What one read found for one projection. ``unread`` carries the reason; a payload only comes with ``read``."""

    projection_id: str
    status: Literal["read", "unread"]
    max_age_s: int = Field(gt=0)
    read_at: datetime
    as_of: datetime | None = None
    producer: str | None = None
    reason: str = ""
    payload: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> ModelFloorProjectionEntry:
        if self.status == "read" and self.as_of is None:
            raise ValueError("a projection that was read carries its as_of")
        if self.status == "unread" and (self.payload or not self.reason):
            raise ValueError("an unread projection carries its reason and no payload")
        return self


class ModelFloorProjectionBundle(_Frozen):
    """The projections one pass read, written for the floor cycle that follows it."""

    read_at: datetime
    entries: dict[str, ModelFloorProjectionEntry]


class ModelFloorProjectionTickRequest(_Frozen):
    """The flags of one pass of the reader."""

    home: str = Field(min_length=1)


class ModelFloorProjectionTickResult(_Frozen):
    """Where the bundle was written and how many projections were read and unread."""

    output_path: str
    read: int
    unread: int


class ModelFloorProjectionPublishOverlay(_Frozen):
    """Overlay of a producer that publishes one floor projection: the bus it publishes on and the id it publishes under."""

    bus: Literal["kafka", "inmemory"]
    bus_lane: str | None = None
    # A broker named directly, when this deployment's bus is not on a declared lane; it wins over bus_lane.
    kafka_bootstrap: str | None = None
    # OMN-25103: the broker a producer's event copy goes to, when it is not the snapshot's broker. A producer
    # that names neither publishes its event where it publishes its snapshot.
    event_bus_lane: str | None = None
    event_kafka_bootstrap: str | None = None
    projection_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    # The share of the producer's request limit above which a publication warns (OMN-26167).
    size_warning_share: SizeWarningShare = DEFAULT_SIZE_WARNING_SHARE

    @model_validator(mode="after")
    def _kafka_names_its_broker(self) -> ModelFloorProjectionPublishOverlay:
        if self.bus == "kafka" and not (self.bus_lane or self.kafka_bootstrap):
            raise ValueError("the kafka bus needs a bus_lane or a kafka_bootstrap")
        if self.bus != "kafka" and (self.event_bus_lane or self.event_kafka_bootstrap):
            raise ValueError("an event broker needs the kafka bus")
        return self

    def for_event(self) -> ModelFloorProjectionPublishOverlay:
        """The overlay the event copy publishes with.

        The event's broker is the one the overlay names for it; else the lane's broker when the overlay names a lane
        (the runtime's projection writer subscribes on the lane, while a bootstrap serves the snapshot's reader);
        else the overlay's own broker.
        """
        if self.event_bus_lane or self.event_kafka_bootstrap:
            return self.model_copy(
                update={
                    "bus_lane": self.event_bus_lane,
                    "kafka_bootstrap": self.event_kafka_bootstrap,
                }
            )
        if self.bus == "kafka" and self.bus_lane and self.kafka_bootstrap:
            return self.model_copy(update={"kafka_bootstrap": None})
        return self


class ModelFloorProjectionDeclaration(_Frozen):
    """A contract's declaration of one document a node publishes as a floor projection."""

    topic: str = Field(min_length=1)
    overlay_id: str = Field(min_length=1)
    projection_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    # Bytes left under the producer's request limit for each record's key and headers.
    headroom_bytes: int = Field(gt=0)


class ModelFloorProjectionPublishRequest(_Frozen):
    """One publication pass of a producer: the directory its source lives in."""

    source_dir: str = Field(min_length=1)


class ModelFloorProjectionPublishResult(_Frozen):
    """What one publication pass did."""

    published: bool
    projection_id: str
    as_of: datetime | None = None
    entries: int = 0
    reason: str = ""
