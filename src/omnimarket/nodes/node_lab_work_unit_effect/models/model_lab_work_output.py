# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and results of the handler that cuts and fills a receipt's output (OMN-28657)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    OutputRepresentation,
)


class ModelProducerCeiling(BaseModel):
    """The largest record the producer that publishes a receipt accepts.

    ``max_request_size`` None means the transport has no ceiling (in memory). A
    ceiling that was never read is the absence of this object.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_request_size: int | None


class ModelLabWorkOutputCutRequest(BaseModel):
    """The end of a log: ``lead`` bytes before the slice (up to three), then the slice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window: bytes
    lead: int = Field(..., ge=0, le=3)
    source_size: int = Field(..., ge=0)


class ModelLabWorkOutputCut(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    output: str
    sent_source_bytes: int = Field(..., ge=0)
    omitted_source_bytes: int = Field(..., ge=0)
    representation: OutputRepresentation


class ModelLabWorkReceiptOutputRequest(BaseModel):
    """A receipt built without output, and what its output is read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt: ModelLabWorkUnitReceipt
    log: Path
    #: True only once this runner started this unit's process.
    started: bool
    requested_bytes: int | None
    ceiling: ModelProducerCeiling | None


__all__ = [
    "ModelLabWorkOutputCut",
    "ModelLabWorkOutputCutRequest",
    "ModelLabWorkReceiptOutputRequest",
    "ModelProducerCeiling",
]
