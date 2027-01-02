# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Controller ticks as the compared ledger and the audit hold them (OMN-23757).

Shared because the snapshot effect node's ledger handler reads and writes them and the tick
orchestrator hands them to it. A compared tick is keyed by the controller's tick number with the
moment its facts describe: the number alone starts again when the controller's state is reset.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumControllerTickAuditVerdict(StrEnum):
    """RED: a controller tick was never compared. UNREAD: the audit could not be made."""

    GREEN = "green"
    RED = "red"
    UNREAD = "unread"


class ModelComparedTick(BaseModel):
    """One controller tick the orchestrator compared."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    controller_tick: int = Field(ge=1, description="The controller tick id compared.")
    observed_at: datetime = Field(
        description="The moment the controller's facts for that tick describe."
    )


class ModelControllerTickAuditSpec(BaseModel):
    """What one audit reads of the controller's tick log, and the clock it judges by."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    controller_ticks_path: str = Field(min_length=1)
    tail_bytes: int = Field(ge=1)
    grace_seconds: int = Field(ge=0)
    now: datetime


class ModelControllerTickLedgerRequest(BaseModel):
    """Record a compared tick, read the compared ticks, and audit them when asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    journal_path: str | None = Field(
        default=None,
        description="The compared ledger file; None keeps the ticks in the handler's memory.",
    )
    record: ModelComparedTick | None = None
    audit: ModelControllerTickAuditSpec | None = None


class ModelControllerTickAuditResult(BaseModel):
    """What the audit found: the verdict, how many ticks it saw, and the ids it names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumControllerTickAuditVerdict
    audited: int = Field(default=0, ge=0)
    uncompared: tuple[int, ...] = Field(
        default=(),
        description="Controller ticks with no compared entry, past grace, ascending.",
    )
    pending: tuple[int, ...] = Field(
        default=(),
        description="Ticks not compared yet and younger than the grace, ascending.",
    )
    detail: str = ""


class ModelControllerTickLedgerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    compared: tuple[ModelComparedTick, ...] = ()
    audit: ModelControllerTickAuditResult | None = None


__all__: list[str] = [
    "EnumControllerTickAuditVerdict",
    "ModelComparedTick",
    "ModelControllerTickAuditResult",
    "ModelControllerTickAuditSpec",
    "ModelControllerTickLedgerRequest",
    "ModelControllerTickLedgerResult",
]
