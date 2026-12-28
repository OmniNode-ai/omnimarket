# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and results of the handlers that choose and fill a receipt's output (OMN-28657)."""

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


class ModelLabWorkOutputFormRequest(BaseModel):
    """The facts the choice between today's message and the new form reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requested_bytes: int | None
    #: None when no log will be read or its size is unreadable.
    log_size: int | None
    ceiling: ModelProducerCeiling | None
    declared_default: int
    code_draft: bool


class ModelLabWorkOutputForm(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    new_form: bool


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
    code_draft: bool
    ceiling: ModelProducerCeiling | None


__all__ = [
    "ModelLabWorkOutputCut",
    "ModelLabWorkOutputCutRequest",
    "ModelLabWorkOutputForm",
    "ModelLabWorkOutputFormRequest",
    "ModelLabWorkReceiptOutputRequest",
    "ModelProducerCeiling",
]
