# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and answer of each part of the delivery reader."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SkipValidation

from omnimarket.models.model_github_gateway_io import (
    ModelCommitCheckRunsResult,
    ModelCommitStatusesResult,
)
from omnimarket.models.model_proof_gate_reading import (
    ModelProofText,
)
from omnimarket.models.model_required_contexts_query import (
    ModelRequiredContextsAnswer,
)
from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
)


class _Request(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDeliveryProofRequest(_Request):
    repo: str
    number: int
    base: str
    head: str


class ModelGatewayProofRequest(ModelDeliveryProofRequest):
    gateway: SkipValidation[Any]


class ModelProofReadRequest(ModelDeliveryProofRequest):
    request_type: SkipValidation[Any]
    gate: SkipValidation[Any]


class ModelProofRunRequest(ModelDeliveryProofRequest):
    gateway: SkipValidation[Any]
    ledger: SkipValidation[Any]
    now: SkipValidation[Callable[[], datetime]]
    max_pages: int
    patch_ids: SkipValidation[Any]


class ModelGatewayProofText(_Request):
    text: ModelProofText | None


class ModelProjectionPageRequest(_Request):
    source: SkipValidation[Any]
    topic: str
    repo: str
    number: int
    max_pages: int


class ModelLedgerWindowRequest(_Request):
    ledger: SkipValidation[Any]
    since: datetime
    until: datetime
    max_pages: int
    correlation_id: UUID
    pr: str | None = None
    ticket: str | None = None
    kinds: tuple[str, ...] = ()


class ModelProofNoticeRequest(_Request):
    ledger: SkipValidation[Any]
    since: datetime
    until: datetime
    max_pages: int
    correlation_id: UUID


class ModelLedgerWindow(_Request):
    rows: tuple[ModelWorkLedgerRowRecord, ...]


class ModelRequiredRollupRequest(_Request):
    repo: str
    number: int
    base: str
    head: str
    required: SkipValidation[ModelRequiredContextsAnswer]
    checks: SkipValidation[ModelCommitCheckRunsResult]
    statuses: SkipValidation[ModelCommitStatusesResult]
    now: datetime
    ci_read_at: str
    required_names_max_age: timedelta


class ModelRedTimingRequest(_Request):
    rollup: SkipValidation[ModelRequiredRollup]
    jobs: SkipValidation[ModelCommitCheckRunsResult]
    head: str


class ModelRedTiming(_Request):
    timing: dict[str, tuple[str, tuple[str, ...]]]


class ModelDeliveryBindRequest(_Request):
    """The live collaborators of one binding; they are passed through, not judged."""

    container: SkipValidation[Any]
    bus: SkipValidation[Any]
    required_source: SkipValidation[Any]
    red_facts: SkipValidation[Any]
    red_answer: SkipValidation[Any] = None
    proof: SkipValidation[Any] = None
    patch_ids: SkipValidation[Any] = None
    standing_orders: SkipValidation[Any] = None
    now: SkipValidation[Callable[[], datetime]]
    ledger_window: timedelta
    max_pages: int
    required_names_max_age: timedelta | None = None
    draft_guard_steps: tuple[str, ...]
    pr_state_policy: SkipValidation[Any]
    projection_url: str
    timeout_s: float


class ModelDeliveryBound(_Request):
    ports: SkipValidation[Any]
