# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request, reading, exposure record and result of one experiment assignment (OMN-28968)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from omnimarket.models.experiment.model_experiment_settings import (
    EnumSubjectKind,
    ExperimentName,
    Reference,
)
from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest


class EnumRecordReadStatus(StrEnum):
    READ = "read"
    MISSING = "missing"
    INVALID = "invalid"
    UNANSWERED = "unanswered"


class EnumAssignmentReason(StrEnum):
    ASSIGNED = "assigned"
    #: The job's start record already named its variant; the record in force does not change it.
    STARTED = "started"
    OFF = "off"
    PAUSED = "paused"
    NOT_STARTED = "not_started"
    OUT_OF_SCOPE = "out_of_scope"
    ENDED = "ended"
    RECORD_MISSING = "record_missing"
    RECORD_INVALID = "record_invalid"
    STORE_UNANSWERED = "store_unanswered"
    COPY_STALE = "copy_stale"
    NO_SUBJECT_ID = "no_subject_id"
    REFERENCE_NOT_APPROVED = "reference_not_approved"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelExperimentRecordReading(_Frozen):
    """One read of one experiment's entry: its state, the entry as stored and when the copy was read."""

    status: EnumRecordReadStatus
    entry: dict[str, JsonValue] | None = None
    read_at: AwareDatetime


class ModelExperimentExposure(_Frozen):
    """The one trace of one subject's assignment.

    ``exposure_id`` is a digest of the experiment, subject, variant and reference: a duplicate or a late copy has the
    same one, and two different assignments of a subject do not.
    """

    exposure_id: str = Field(min_length=1)
    experiment: ExperimentName
    subject_kind: EnumSubjectKind
    subject_id: str
    # None: the baseline ran.
    variant: ExperimentName | None = None
    reference: Reference
    revision: int | None = None
    reason: EnumAssignmentReason
    assigned_at: AwareDatetime


class ModelExperimentAssignmentRequest(_Frozen):
    correlation_id: str = Field(min_length=1)
    experiment: ExperimentName
    subject_kind: EnumSubjectKind
    subject_id: str = ""
    # The class of the work, matched against the record's scopes.
    scope: str = ""
    # What the consumer does with no experiment: declared by its own contract, never read from the record.
    baseline_reference: Reference
    # The operations and routing entries the consumer offers; a record naming any other gets the baseline.
    approved_references: tuple[Reference, ...]
    # The oldest copy of the record the consumer accepts.
    max_copy_age_s: int = Field(ge=0)
    # The job's start record, when it has one: its variant is kept.
    started: ModelExperimentExposure | None = None


class ModelExperimentAssignmentResult(_Frozen):
    correlation_id: str
    exposure: ModelExperimentExposure
    # The delivery request to publish: an ALARM, or the OK that ends this experiment's open episode; None for a job
    # that keeps its start record.
    alarm: ModelLabAlarmDeliveryRequest | None = None
