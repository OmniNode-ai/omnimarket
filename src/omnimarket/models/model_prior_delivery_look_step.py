# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records of the prior-delivery look's step: a waiting line, what is stored, and a pass (OMN-28678)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_prior_delivery_look import (
    EnumPriorDeliveryReason,
    EnumPriorDeliveryVerdict,
)
from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryBase,
    ModelPriorDeliveryBoundLabel,
    ModelPriorDeliveryPlace,
    ModelPriorDeliveryQuote,
)


class ModelPriorDeliveryLine(BaseModel):
    """One waiting line of the queue, its state and text read together in one snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_id: str
    position: int
    text_digest: str
    ticket: str
    code: bool
    bases: tuple[ModelPriorDeliveryBase, ...]
    proves: tuple[str, ...]
    appends: tuple[str, ...]
    quotes: tuple[ModelPriorDeliveryQuote, ...]
    read_at: str | None
    quoted_digest: str


class ModelPriorDeliveryRecord(BaseModel):
    """What one look at one line left: a completed record or a failed observation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    completed: bool
    line_id: str
    text_digest: str
    commit_key: str | None
    repository: str | None
    base: str | None
    commit: str | None
    labels: tuple[str, ...]
    verdict: EnumPriorDeliveryVerdict
    reason: EnumPriorDeliveryReason | None
    detail: str
    bound: tuple[ModelPriorDeliveryBoundLabel, ...]
    read_at: str | None
    quoted_digest: str
    observed_at: datetime


class ModelPriorDeliveryReasonCount(BaseModel):
    """How many lines of a pass were not judged for one reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumPriorDeliveryReason
    lines: int


class ModelPriorDeliveryPass(BaseModel):
    """What one pass leaves; a failed discovery names its operation and reason and no line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    started_at: datetime
    ended_at: datetime
    lines_seen: int
    judged: int
    not_judged: tuple[ModelPriorDeliveryReasonCount, ...]
    store_failures: int
    place: ModelPriorDeliveryPlace | None
    failed_operation: str | None
    failure_reason: str | None


class ModelPriorDeliveryLookRequest(BaseModel):
    """One start of the step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str


class ModelPriorDeliveryLookResult(BaseModel):
    """Whether the step ran, why not when it did not, and the pass record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ran: bool
    reason: str = ""
    pass_record: ModelPriorDeliveryPass | None = None
