# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The change asked about and the notices still open on it."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, SkipValidation

from omnimarket.models.model_proof_gate_reading import (
    NOTICE_TYPES,
    ROW_RE,
    ModelLedgerNotice,
)
from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_proof_gate import (
    ModelProofGatePolicy,
)


class ModelLedgerNoticeFoldRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    policy: ModelProofGatePolicy
    rows: SkipValidation[tuple[ModelWorkLedgerRowRecord, ...] | None]
    at: datetime
    repo: str
    number: int


class ModelLedgerNoticeFold(BaseModel):
    """None means the window was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    notices: tuple[ModelLedgerNotice, ...] | None


__all__ = [
    "NOTICE_TYPES",
    "ROW_RE",
    "ModelLedgerNoticeFold",
    "ModelLedgerNoticeFoldRequest",
]
