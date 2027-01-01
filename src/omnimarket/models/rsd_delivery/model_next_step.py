# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answer of the next-step decision: observations, one named exception, or a refusal."""

from __future__ import annotations

import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord


class AnswerKind(StrEnum):
    """One closed set of the protocol."""

    observations = "observations"
    exception = "exception"
    refusal = "refusal"


class NextStep(StrEnum):
    """One closed set of the protocol."""

    check_pending = "check_pending"
    check_red = "check_red"
    check_green = "check_green"
    merged = "merged"
    adoption = "adoption"
    first_use = "first_use"
    diagnose_cause = "diagnose_cause"


class NamedException(StrEnum):
    """One closed set of the protocol."""

    source_unread = "source_unread"
    head_disagrees = "head_disagrees"
    adoption_unread = "adoption_unread"
    first_use_unread = "first_use_unread"
    reader_missing = "reader_missing"
    reader_refused = "reader_refused"
    proof_missing = "proof_missing"
    draft_held = "draft_held"


class ExceptionStep(StrEnum):
    """One closed set of the protocol."""

    reread_failed_source = "reread_failed_source"
    reread_at_new_head = "reread_at_new_head"
    reread_worker_revision = "reread_worker_revision"
    reread_real_use = "reread_real_use"
    run_independent_reader = "run_independent_reader"
    address_reader_refusal = "address_reader_refusal"
    run_proof_at_head = "run_proof_at_head"
    hold_draft = "hold_draft"


class ObservationWord(StrEnum):
    """One closed set of the protocol."""

    merged = "merged"
    adopted = "adopted"
    check_pending = "check_pending"
    check_red = "check_red"
    check_green = "check_green"
    reading_missing = "reading_missing"
    reading_refused = "reading_refused"
    reading_accepted = "reading_accepted"
    closed = "closed"


class ModelNextStep(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    kind: AnswerKind
    observations: tuple[ObservationWord, ...]
    step: NextStep | None
    exception: NamedException | None
    exception_step: ExceptionStep | None
    owner: str | None
    reason: str
    refusal_reason: str | None


class ModelAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    next_step: ModelNextStep
    action_key: str


class ModelRsdDeliveryObserveComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence: ModelEvidenceRecord
    request_id: str

    @field_validator("evidence", mode="before")
    @classmethod
    def decode_wire_evidence(cls, value: object) -> object:
        """The bus hands over decoded JSON. Keep strict JSON rules on the nested record."""
        if not isinstance(value, dict):
            return value
        try:
            wire = json.dumps(value, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise ValueError("evidence is not JSON") from exc
        return ModelEvidenceRecord.model_validate_json(wire, strict=True)


class ModelRsdDeliveryObserveComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: ModelAnswer
