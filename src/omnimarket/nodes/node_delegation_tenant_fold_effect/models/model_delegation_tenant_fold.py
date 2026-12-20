# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of the cloud delegation tenant fold (OMN-27910)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelTenantWireRecord(BaseModel):
    """One record as the door wrote it on a tenant wire topic: the topic, key, value and headers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wire_topic: str = Field(min_length=1)
    key: bytes | None = None
    value: bytes
    headers: tuple[tuple[str, bytes], ...] = ()


class ModelTenantFoldRequest(BaseModel):
    """One record to fold and the canonical topics the fold declares (from its contract)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record: ModelTenantWireRecord
    canonical_topics: frozenset[str] = Field(min_length=1)


class ModelTenantFoldOutcome(BaseModel):
    """What the fold does with one record: publish it on the canonical topic under its tenant, or refuse it by name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["folded", "refused"]
    reason: str = ""
    tenant_slug: str | None = None
    tenant_id: str | None = None
    topic: str | None = None
    key: bytes | None = None
    value: bytes | None = None
    headers: tuple[tuple[str, bytes], ...] = ()


__all__ = ["ModelTenantFoldOutcome", "ModelTenantFoldRequest", "ModelTenantWireRecord"]
