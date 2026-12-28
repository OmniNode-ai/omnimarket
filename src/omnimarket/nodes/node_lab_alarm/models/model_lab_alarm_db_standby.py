# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings, readings, input and output of the lab alarm's db-standby condition (OMN-28366)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ModelDbStandbySettings(BaseModel):
    """The settings store's record ``node_lab_alarm_db_standby``: how the primary is read and the limits.

    No key has a default and no file of this node holds a value. ``password_ref`` is the NAME of the secret, never
    the secret. Any login that may connect can read ``pg_replication_slots`` and this bound; a login without
    ``pg_read_all_stats`` sees no replay position, and the condition then measures what the standby has flushed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1)
    db_user: str = Field(min_length=1)
    password_ref: str = Field(min_length=1)
    #: The replication slot of the standby that must exist and be connected.
    slot_name: str = Field(min_length=1)
    #: A connected standby further behind the primary than this many bytes of write-ahead log is a breach.
    max_behind_bytes: int = Field(ge=1)
    #: A slot (any slot) that makes the primary keep more write-ahead log than this is a breach.
    max_retained_wal_bytes: int = Field(ge=1)
    connect_timeout_seconds: int = Field(ge=1)
    #: Consecutive breaching runs a subject needs before it alarms.
    persist_runs: int = Field(ge=1)
    #: Where each subject's count of consecutive breaching runs is kept between runs.
    streak_path: str = Field(min_length=1)


class ModelDbSlotReading(BaseModel):
    """One replication slot as the primary reports it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_name: str = Field(min_length=1)
    active: bool
    #: ``reserved``, ``extended``, ``unreserved`` or ``lost``; None before the slot has reserved anything.
    wal_status: str | None
    #: Bytes of write-ahead log between the primary's position and the slot's restart position.
    retained_bytes: int | None
    #: Bytes between the primary's position and the standby's replay position; None when the login cannot see it.
    replay_behind_bytes: int | None


class ModelDbPrimaryReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    in_recovery: bool
    #: ``max_slot_wal_keep_size`` in bytes; None when it is unbounded (-1).
    slot_wal_keep_bytes: int | None
    slots: tuple[ModelDbSlotReading, ...]


class EnumDbStandbyOutcome(StrEnum):
    """OK: the standby is connected and inside every limit. ALARM: a limit is breached. INDETERMINATE: the settings or the primary cannot be read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelDbStandbyCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without keeping a streak or delivering, so a probe changes nothing.
    write: bool = True


class ModelDbStandbyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDbStandbyOutcome
    alarms: tuple[str, ...]
    readings: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects are still waiting on their streak.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumDbStandbyOutcome",
    "ModelDbPrimaryReading",
    "ModelDbSlotReading",
    "ModelDbStandbyCommand",
    "ModelDbStandbyResult",
    "ModelDbStandbySettings",
]
