# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads one experiment's record from the settings store and assigns one subject (OMN-28968).

Published for every request: the result, whose exposure is the assignment's one trace, and, when the record is
missing, unreadable, stale or ended, the delivery request for the lab alarm.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, JsonValue, ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    read_store_record,
)
from omnimarket.models.experiment.model_experiment_assignment import (
    EnumAssignmentReason,
    EnumRecordReadStatus,
    ModelExperimentAssignmentRequest,
    ModelExperimentAssignmentResult,
    ModelExperimentExposure,
    ModelExperimentRecordReading,
)
from omnimarket.models.experiment.model_experiment_settings import (
    SHARE_WHOLE,
    EnumExperimentState,
    ModelExperimentSettingsRecord,
    ModelExperimentVariant,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "experiment_records"

_ALARM_REASONS = frozenset(
    {
        EnumAssignmentReason.NO_SUBJECT_ID,
        EnumAssignmentReason.RECORD_MISSING,
        EnumAssignmentReason.RECORD_INVALID,
        EnumAssignmentReason.STORE_UNANSWERED,
        EnumAssignmentReason.COPY_STALE,
        EnumAssignmentReason.ENDED,
        EnumAssignmentReason.REFERENCE_NOT_APPROVED,
    }
)
_UNREAD_REASONS = {
    EnumRecordReadStatus.MISSING: EnumAssignmentReason.RECORD_MISSING,
    EnumRecordReadStatus.INVALID: EnumAssignmentReason.RECORD_INVALID,
    EnumRecordReadStatus.UNANSWERED: EnumAssignmentReason.STORE_UNANSWERED,
}
_STATE_REASONS = {
    EnumExperimentState.OFF: EnumAssignmentReason.OFF,
    EnumExperimentState.PAUSED: EnumAssignmentReason.PAUSED,
}


class HandlerExperimentAssignment:
    """``handle(ModelExperimentAssignmentRequest) -> [result]`` or ``[result, alarm request]``.

    ``decide`` is the one assignment rule, with no I/O and no clock: a caller that cannot reach the bus runs it on its
    own copy of the record and states when that copy was read. Anything short of a valid, fresh, running record gives
    the consumer's baseline reference.
    """

    def _store(self) -> ProtocolOverlayStore | None:
        """The store this process declares."""
        return declared_store_from_inputs(OVERLAY_ID)

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def _entry(
        self, name: str
    ) -> tuple[EnumRecordReadStatus, dict[str, JsonValue] | None]:
        """The state of one experiment's entry. Every call reads the store, so a switch reaches the next job."""
        try:
            store = self._store()
            if store is None:
                return EnumRecordReadStatus.UNANSWERED, None
            record = read_store_record(store, OVERLAY_ID)
        except Exception:  # any backend failure is one fact: the store did not answer
            return EnumRecordReadStatus.UNANSWERED, None
        if record is None:
            return EnumRecordReadStatus.MISSING, None
        document = record.get("document")
        if not isinstance(document, Mapping):
            return EnumRecordReadStatus.INVALID, None
        records = document.get("record", {})
        if not isinstance(records, Mapping):
            return EnumRecordReadStatus.INVALID, None
        if name not in records:
            return EnumRecordReadStatus.MISSING, None
        entry = records[name]
        if not isinstance(entry, dict):
            return EnumRecordReadStatus.INVALID, None
        return EnumRecordReadStatus.READ, entry

    def handle(self, request: ModelExperimentAssignmentRequest) -> list[BaseModel]:
        status, entry = EnumRecordReadStatus.UNANSWERED, None
        # A job with a start record of its own keeps it, so nothing is read for it.
        if self._started_for(request) is None:
            status, entry = self._entry(request.experiment)
        read_at = self._now()
        reading = ModelExperimentRecordReading(
            status=status, entry=entry, read_at=read_at
        )
        result = self.decide(request, reading, self._now())
        return [result] if result.alarm is None else [result, result.alarm]

    @staticmethod
    def _digest(
        request: ModelExperimentAssignmentRequest, *assigned: str | None
    ) -> str:
        """The digest of the experiment and subject, followed by whatever of the assignment is given."""
        payload = json.dumps(
            [
                request.experiment,
                request.subject_kind.value,
                request.subject_id,
                *assigned,
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    @staticmethod
    def _started_for(
        request: ModelExperimentAssignmentRequest,
    ) -> ModelExperimentExposure | None:
        """The job's own start record, or ``None``; another job's record is ignored."""
        started = request.started
        if started is None or (
            started.experiment,
            started.subject_kind,
            started.subject_id,
        ) != (request.experiment, request.subject_kind, request.subject_id):
            return None
        return started

    @staticmethod
    def _alarm(
        request: ModelExperimentAssignmentRequest, reason: EnumAssignmentReason
    ) -> ModelLabAlarmDeliveryRequest:
        """An ALARM for a defect, else the OK that ends this experiment's open episode."""
        condition = f"experiment_record_{request.experiment}"
        if reason not in _ALARM_REASONS:
            return ModelLabAlarmDeliveryRequest(
                correlation_id=request.correlation_id,
                condition=condition,
                outcome=EnumDeliveryCondition.OK,
            )
        return ModelLabAlarmDeliveryRequest(
            correlation_id=request.correlation_id,
            condition=condition,
            outcome=EnumDeliveryCondition.ALARM,
            alarms=(
                ModelLabAlarm(
                    condition=condition,
                    subject=reason.value,
                    detail=f"experiment {request.experiment}: {reason.value}; the baseline ran",
                ),
            ),
        )

    def _result(
        self,
        request: ModelExperimentAssignmentRequest,
        reason: EnumAssignmentReason,
        now: datetime,
        *,
        revision: int | None = None,
        variant: ModelExperimentVariant | None = None,
    ) -> ModelExperimentAssignmentResult:
        """One exposure; with no ``variant`` it is the baseline."""
        name = None if variant is None else variant.name
        reference = (
            request.baseline_reference
            if variant is None
            else variant.operation or variant.routing_entry or ""
        )
        return ModelExperimentAssignmentResult(
            correlation_id=request.correlation_id,
            exposure=ModelExperimentExposure(
                # A duplicate or late trace repeats the id; another variant or reference does not.
                exposure_id=self._digest(request, name, reference),
                experiment=request.experiment,
                subject_kind=request.subject_kind,
                subject_id=request.subject_id,
                variant=name,
                reference=reference,
                revision=revision,
                reason=reason,
                assigned_at=now,
            ),
            alarm=self._alarm(request, reason),
        )

    def decide(
        self,
        request: ModelExperimentAssignmentRequest,
        reading: ModelExperimentRecordReading,
        now: datetime,
    ) -> ModelExperimentAssignmentResult:
        """The variant of one subject under one reading of the record, at ``now``."""
        started = self._started_for(request)
        if started is not None:
            # The job ends as it began, whatever the record now says; it still runs only what the consumer offers.
            if started.reference not in (
                *request.approved_references,
                request.baseline_reference,
            ):
                return self._result(
                    request, EnumAssignmentReason.REFERENCE_NOT_APPROVED, now
                )
            return ModelExperimentAssignmentResult(
                correlation_id=request.correlation_id,
                exposure=started.model_copy(
                    update={"reason": EnumAssignmentReason.STARTED}
                ),
            )
        if not request.subject_id.strip():
            return self._result(request, EnumAssignmentReason.NO_SUBJECT_ID, now)
        if reading.status in _UNREAD_REASONS:
            return self._result(request, _UNREAD_REASONS[reading.status], now)
        if abs((now - reading.read_at).total_seconds()) > request.max_copy_age_s:
            return self._result(request, EnumAssignmentReason.COPY_STALE, now)
        try:
            record = ModelExperimentSettingsRecord.model_validate(reading.entry)
        except ValidationError:
            return self._result(request, EnumAssignmentReason.RECORD_INVALID, now)
        revision = record.revision
        if record.state in _STATE_REASONS:
            return self._result(
                request, _STATE_REASONS[record.state], now, revision=revision
            )
        if now >= record.end:
            return self._result(
                request, EnumAssignmentReason.ENDED, now, revision=revision
            )
        if now < record.start:
            return self._result(
                request, EnumAssignmentReason.NOT_STARTED, now, revision=revision
            )
        if record.subject_kind != request.subject_kind or (
            record.scopes and request.scope not in record.scopes
        ):
            return self._result(
                request, EnumAssignmentReason.OUT_OF_SCOPE, now, revision=revision
            )
        bucket = int(self._digest(request), 16) % SHARE_WHOLE
        # The model holds the shares to SHARE_WHOLE, so one variant's running total passes the bucket.
        running = 0
        for variant in record.variants:
            running += variant.share
            if bucket < running:
                break
        reference = variant.operation or variant.routing_entry
        if reference not in request.approved_references:
            return self._result(
                request,
                EnumAssignmentReason.REFERENCE_NOT_APPROVED,
                now,
                revision=revision,
            )
        return self._result(
            request,
            EnumAssignmentReason.ASSIGNED,
            now,
            revision=revision,
            variant=variant,
        )
