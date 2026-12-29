# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One reading pass over the pool's labels, asked and answered. Labels only, never a token."""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_pool_usage_policy import ModelPoolUsagePolicy


class ModelPoolUsageReadingOperationRequest(BaseModel):
    """Run the pass for one host's pool; the ports are the host's own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    #: The registry root the bus lane is declared under, as the tick is handed it.
    registry_root: str


class ModelPoolUsageReadingRequest(BaseModel):
    """The verdict policy the published command carries, and the topic it is sent on.

    The policy's reading age also says which label is read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: ModelPoolUsagePolicy
    command_topic: str = Field(min_length=1)


class ModelPoolUsageReadingResult(BaseModel):
    """Which labels were read, which answered nothing, and what became of the verdict command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    labels_read: tuple[str, ...] = ()
    labels_unread: tuple[str, ...] = ()
    #: ``published``, ``not_configured`` (this host reads no label, so nothing was done), ``no_bus`` or
    #: ``publish_failed:<type of the refusal>``.
    command_state: str


__all__ = [
    "ModelPoolUsageReadingOperationRequest",
    "ModelPoolUsageReadingRequest",
    "ModelPoolUsageReadingResult",
]
