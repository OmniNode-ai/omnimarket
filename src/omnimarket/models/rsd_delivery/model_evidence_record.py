# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One frozen evidence record of one change."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_evidence_after_merge import ModelAfterMerge
from omnimarket.models.rsd_delivery.model_evidence_checks import ModelChecks
from omnimarket.models.rsd_delivery.model_evidence_history import ModelHistory
from omnimarket.models.rsd_delivery.model_evidence_identity import (
    ModelIdentity,
    ModelPeople,
)
from omnimarket.models.rsd_delivery.model_evidence_readings import ModelReadings


class ModelEvidenceRecord(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    repo: str
    number: int
    identity: ModelIdentity
    people: ModelPeople
    checks: ModelChecks
    readings: ModelReadings
    after_merge: ModelAfterMerge
    history: ModelHistory
