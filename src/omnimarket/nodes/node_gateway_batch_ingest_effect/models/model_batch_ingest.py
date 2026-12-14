# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the stateless batch ingest door."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_gateway_tenant import (
    ModelTenantBinding,
    ModelVerifiedClaims,
)

__all__ = [
    "ModelBatchIngestRequest",
    "ModelBatchIngestResponse",
    "ModelPublishOutcome",
    "ModelTenantBinding",
    "ModelVerifiedClaims",
    "ModelWireRecord",
]


class ModelWireRecord(BaseModel):
    """One admitted record, byte-for-byte what is produced (stamps included)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    key: bytes | None
    value: bytes
    headers: tuple[tuple[str, bytes], ...]
    event_id: str
    kafka_record_size: int


class ModelPublishOutcome(BaseModel):
    """The outcome of one record's own delivery callback."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["published", "publish-refused", "delivery-unconfirmed"]
    detail: str = ""


class ModelBatchIngestRequest(BaseModel):
    """One batch: verified claims plus the decoded JSON document (not yet validated)."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    claims: ModelVerifiedClaims
    document: object


class ModelBatchIngestResponse(BaseModel):
    """The door's answer: an HTTP status and a JSON body."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    body: dict[str, object]


__all__ = [
    "ModelBatchIngestRequest",
    "ModelBatchIngestResponse",
    "ModelPublishOutcome",
    "ModelTenantBinding",
    "ModelVerifiedClaims",
    "ModelWireRecord",
]
