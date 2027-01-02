# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed surface of node_projection_dlq_redrive_effect."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EnumRedriveOutcome(StrEnum):
    REPROJECTED = "reprojected"
    DRY_RUN = "dry_run"
    SKIPPED_NO_SOURCE = "skipped_no_source_coordinates"
    SKIPPED_SOURCE_GONE = "skipped_source_unavailable"
    SKIPPED_TENANT_UNKNOWN = "skipped_tenant_unknown"
    NOT_PROJECTED = "not_projected"
    FAILED = "failed"


class EnumRedriveVerdict(StrEnum):
    REDRIVEN = "redriven"
    PARTIAL = "partial"
    NOTHING_TO_REDRIVE = "nothing_to_redrive"
    DRY_RUN = "dry_run"


class DeadLetterTopicUnavailableError(RuntimeError):
    """The dead-letter topic has no readable partitions; never an empty redrive."""


class QuarantineScanIncompleteError(RuntimeError):
    """The broker stopped answering before the quarantine topic's end was read."""


class EnumHookReplayStop(StrEnum):
    """Why a hook ledger replay ended."""

    COMPLETED = "completed"
    STOP_SWITCH = "stop_switch"
    LIMIT = "limit"
    CONSECUTIVE_ERRORS = "consecutive_errors"
    SCAN_INCOMPLETE = "scan_incomplete"
    COUNT_FAILED = "count_failed"


class ModelProjectionDlqRedriveRequest(BaseModel):
    """Which dead letters to redrive.

    ``correlation_ids`` names the refused records; an empty list means every
    dead letter on the topic. ``dlq_topic`` defaults to the contract's.

    ``from_quarantine`` reads the quarantine topic instead and replays each
    record into the projection that refused it. That replay only counts unless
    ``write`` is set; ``dlq_topic`` then overrides the quarantine topic.

    ``hook_ledger`` replays the hook ledger writer's dead letters into that
    writer, oldest hook event first. It also only counts unless ``write`` is
    set. A write names a ``stop_file``: once that file exists no further record
    is written. ``rate_per_second`` defaults to the contract's and ``limit``
    caps the writes of one run.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_ids: list[str] = Field(default_factory=list)
    dlq_topic: str | None = None
    dry_run: bool = False
    from_quarantine: bool = False
    write: bool = False
    hook_ledger: bool = False
    rate_per_second: float | None = Field(default=None, gt=0, le=100)
    limit: int | None = Field(default=None, ge=1)
    stop_file: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _write_is_a_quarantine_order(self) -> ModelProjectionDlqRedriveRequest:
        if self.write and not (self.from_quarantine or self.hook_ledger):
            raise ValueError("write applies only to a replay")
        if self.write and self.dry_run:
            raise ValueError("write and dry_run contradict each other")
        if self.from_quarantine and self.correlation_ids:
            raise ValueError("a quarantine replay takes no correlation_ids")
        if self.hook_ledger:
            if self.from_quarantine or self.correlation_ids:
                raise ValueError(
                    "a hook ledger replay takes no correlation_ids and no "
                    "from_quarantine"
                )
            if self.write and not self.stop_file:
                raise ValueError("a hook ledger write names a stop_file")
        elif (self.rate_per_second, self.limit, self.stop_file) != (None,) * 3:
            raise ValueError(
                "rate_per_second, limit and stop_file belong to a hook ledger replay"
            )
        return self


class ModelDeadLetterSource(BaseModel):
    """The fields of a dead-letter envelope the redrive reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: str = ""
    failure_reason: str = ""
    source_topic: str | None = None
    source_partition: int | None = None
    source_offset: int | None = None

    def has_source(self) -> bool:
        return (
            bool(self.source_topic)
            and self.source_partition is not None
            and self.source_offset is not None
        )


class ModelRedriveRecordResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumRedriveOutcome
    detail: str = ""


class ModelQuarantineCandidate(BaseModel):
    """One quarantined record a projection writer can take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: tuple[str, ...]
    topic: str
    data: dict[str, Any]
    partition: int = 0
    offset: int = 0


class ModelQuarantineNamedRecord(BaseModel):
    """A record that was not replayed, by its place on the quarantine topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    partition: int
    offset: int
    topic: str
    reason: str


class ModelQuarantineProjectionCounts(BaseModel):
    """One projection's records, and what its tables hold of them.

    ``records`` = ``replayable`` + ``duplicates`` + ``declined``. The
    ``present_*`` counts are rows, per table, under the replayable records'
    own keys, read before and after the writes. ``None`` means not read:
    ``present_after`` without ``write``, either one with ``count_error``.
    """

    model_config = ConfigDict(extra="forbid")

    projection: str
    topic: str
    records: int = 0
    replayable: int = 0
    duplicates: int = 0
    declined: int = 0
    replayed: int = 0
    failed: int = 0
    present_before: dict[str, int] | None = None
    present_after: dict[str, int] | None = None
    count_error: str = ""


class ModelQuarantineReplayReport(BaseModel):
    """Every record read is in ``unreadable``, ``no_writer_by_topic`` or a
    projection's ``records``."""

    model_config = ConfigDict(extra="forbid")

    write: bool
    scan_complete: bool = True
    records_read: int = 0
    unreadable: int = 0
    no_writer_by_topic: dict[str, int] = Field(default_factory=dict)
    projections: list[ModelQuarantineProjectionCounts] = Field(default_factory=list)
    named: list[ModelQuarantineNamedRecord] = Field(default_factory=list)
    named_omitted: int = 0


class ModelHookReplayCandidate(BaseModel):
    """The identity the hook ledger writer derives for one dead-lettered record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    event_sha: str
    envelope_id: str
    occurred_at: datetime


class ModelHookReplayHeld(BaseModel):
    """One replayable record: its identity, its source place and where its body
    is spooled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate: ModelHookReplayCandidate
    topic: str
    partition: int
    offset: int
    position: int
    length: int


class ModelHookReplayReport(BaseModel):
    """Counts of one hook ledger replay.

    ``records_read`` = ``replayable`` + ``duplicates`` + the ``refused`` counts.
    ``replayable`` = ``inserted`` + ``already_there`` + ``failed`` +
    ``not_attempted`` on a write. ``present_*`` and ``absent_*`` count the
    replayable events the table holds and lacks; ``None`` means not read.
    """

    model_config = ConfigDict(extra="forbid")

    write: bool
    stop_reason: EnumHookReplayStop = EnumHookReplayStop.COMPLETED
    records_read: int = 0
    replayable: int = 0
    duplicates: int = 0
    refused: dict[str, int] = Field(default_factory=dict)
    present_before: int | None = None
    absent_before: int | None = None
    same_event_id_other_body: int | None = None
    inserted: int = 0
    already_there: int = 0
    failed: int = 0
    not_attempted: int = 0
    present_after: int | None = None
    absent_after: int | None = None
    count_error: str = ""
    named: list[ModelQuarantineNamedRecord] = Field(default_factory=list)
    named_omitted: int = 0


class ModelProjectionDlqRedriveResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dlq_topic: str
    dead_letters_read: int
    reprojected: int
    skipped: int
    failed: int
    verdict: EnumRedriveVerdict
    records: list[ModelRedriveRecordResult]
    quarantine: ModelQuarantineReplayReport | None = None
    hook_replay: ModelHookReplayReport | None = None
