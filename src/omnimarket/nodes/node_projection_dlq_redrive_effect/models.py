# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed surface of node_projection_dlq_redrive_effect."""

from __future__ import annotations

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


class ModelProjectionDlqRedriveRequest(BaseModel):
    """Which dead letters to redrive.

    ``correlation_ids`` names the refused records; an empty list means every
    dead letter on the topic. ``dlq_topic`` defaults to the contract's.

    ``from_quarantine`` reads the quarantine topic instead and replays each
    record into the projection that refused it. That replay only counts unless
    ``write`` is set; ``dlq_topic`` then overrides the quarantine topic.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_ids: list[str] = Field(default_factory=list)
    dlq_topic: str | None = None
    dry_run: bool = False
    from_quarantine: bool = False
    write: bool = False

    @model_validator(mode="after")
    def _write_is_a_quarantine_order(self) -> ModelProjectionDlqRedriveRequest:
        if self.write and not self.from_quarantine:
            raise ValueError("write applies only to a from_quarantine replay")
        if self.write and self.dry_run:
            raise ValueError("write and dry_run contradict each other")
        if self.from_quarantine and self.correlation_ids:
            raise ValueError("a quarantine replay takes no correlation_ids")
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
