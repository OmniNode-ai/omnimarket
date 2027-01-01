# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the code graph inventory: every node and host unit, and what last ran it (OMN-24916)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

#: The word a row carries when every evidence source was read and none names it.
NO_EVIDENCE = "none"


class EnumInventoryKind(StrEnum):
    NODE = "node"
    UNIT = "unit"


class EnumEvidenceSource(StrEnum):
    DISPATCH = "dispatch"
    LOADED_UNIT = "loaded-unit"
    JOB_RECORD = "job-record"
    LEDGER = "ledger"


class ModelInventoryEvidenceText(BaseModel):
    """The text of one evidence source the caller read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: EnumEvidenceSource
    text: str
    #: When the caller read it; the time of a loaded-unit sighting, which carries none of its own.
    read_at: datetime


class ModelCodeGraphInventoryCommand(BaseModel):
    """The registry root to list and the evidence files to read it against."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repos_root: str = Field(min_length=1)
    ref: str = Field(default="origin/HEAD", min_length=1)
    #: The read time; the handler's clock when absent.
    now: datetime | None = None
    #: The days a sighting counts as evidence.
    window_days: int = Field(ge=1)
    #: A file larger than this is not read.
    max_file_bytes: int = Field(ge=1)
    dispatch_logs: tuple[str, ...] = ()
    loaded_units: tuple[str, ...] = ()
    job_records: tuple[str, ...] = ()
    ledgers: tuple[str, ...] = ()


class ModelInventoryRow(BaseModel):
    """One node contract or one declared host unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumInventoryKind
    name: str
    repo: str
    path: str
    layer: str | None
    should_run: str
    #: ``<source>@<UTC time>``, ``none``, or ``unread:<sources>`` when a source was not read.
    last_evidence: str


class ModelCodeGraphInventoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelInventoryRow, ...]
    unread_sources: tuple[EnumEvidenceSource, ...]
