# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ring host's verdict on one digest of a lab-wide overlay (OMN-27316)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelOverlayRingReceipt(BaseModel):
    """A passing receipt, or a refusal naming the error. Exactly one of the two."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    ring_host: str = Field(min_length=1)
    passed: bool
    error: str | None = Field(default=None, min_length=1)
    probed_at: datetime

    @model_validator(mode="after")
    def _a_refusal_names_its_error(self) -> ModelOverlayRingReceipt:
        if self.passed and self.error is not None:
            raise ValueError("a passing receipt names no error")
        if not self.passed and self.error is None:
            raise ValueError("a refusal names the error that stopped the digest")
        return self


class ModelOverlayRingProbeRequest(BaseModel):
    """Probe the ring host's current snapshot of one overlay, if it holds a digest no receipt names yet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: str = Field(min_length=1)


class ModelOverlayRingProbeResult(BaseModel):
    """What one pass did: the receipt it published, or why it published none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: str
    receipt: ModelOverlayRingReceipt | None = None
    skipped: str | None = None


__all__ = [
    "ModelOverlayRingProbeRequest",
    "ModelOverlayRingProbeResult",
    "ModelOverlayRingReceipt",
]
