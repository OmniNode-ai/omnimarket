# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and plan of the old-topic republish mapping (OMN-19609, plan L12)."""

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkLedgerRepublishAcceptedRow(BaseModel):
    """One accepted-row event, in the fields the old topics need."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    row_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_row: str = Field(min_length=1)
    source: str = Field(default="onex-ledger", min_length=1)
    ledger_seq: int | None = Field(default=None, ge=1)
    legacy_ordinal: int | None = Field(default=None, ge=1)


class ModelWorkLedgerRepublishRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_id: str = Field(min_length=1)
    rows: tuple[ModelWorkLedgerRepublishAcceptedRow, ...]


class ModelWorkLedgerRepublishCommand(BaseModel):
    """One event to hand to the emit path, for one old row topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    event_type: str
    event_id: str
    correlation_id: str
    payload: dict[str, object]


class ModelWorkLedgerRepublishRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    reason: str


class ModelWorkLedgerRepublishPlan(BaseModel):
    """Commands in input order, and the rows that could not be mapped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    commands: tuple[ModelWorkLedgerRepublishCommand, ...] = ()
    refused: tuple[ModelWorkLedgerRepublishRefusal, ...] = ()
