# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader rows and the proof answer of one change."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_evidence_reading import ModelSourceReading


class ReaderVerdict(StrEnum):
    """One closed set of the protocol."""

    accepted = "accepted"
    refused = "refused"


class ModelReaderRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    lane: str
    verdict: ReaderVerdict
    head: str


class ModelProofAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    head: str | None
    passed: bool | None
    reasons: tuple[str, ...]


class ModelReadings(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    rows: tuple[ModelReaderRow, ...]
    proof: ModelProofAnswer
