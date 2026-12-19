# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of the delegation cloud forwarder (OMN-27910)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDelegationIntake(BaseModel):
    """One intake of one source topic: what was kept for the door and what was not, by reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kept: int = Field(default=0, ge=0)
    other_tenant: int = Field(default=0, ge=0)
    unattributed: int = Field(default=0, ge=0)
    unreadable: int = Field(default=0, ge=0)


class ModelDelegationCloudForwardOutcome(BaseModel):
    """One forwarder tick over every source topic: what it read, kept, skipped and sent, and the door's last answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    read: int = 0
    kept: int = 0
    other_tenant: int = 0
    unattributed: int = 0
    unreadable: int = 0
    sent: int = 0
    parked: int = 0
    outbox: int = 0
    lag: int = 0
    status: int | None = None
    detail: str = ""
    sent_keys: tuple[str, ...] = ()


__all__ = ["ModelDelegationCloudForwardOutcome", "ModelDelegationIntake"]
