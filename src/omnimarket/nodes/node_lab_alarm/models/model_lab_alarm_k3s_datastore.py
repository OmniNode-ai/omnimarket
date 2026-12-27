# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's k3s-datastore condition (OMN-28167)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumK3sDatastoreOutcome(StrEnum):
    """OK: both limits read and held. ALARM: one is breached. INDETERMINATE: none is breached and a side was not read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelK3sDatastoreCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelK3sDatastoreResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumK3sDatastoreOutcome
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects breached on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    #: The newest compaction that moved the compact revision, when the journal window holds one.
    last_compaction_at: AwareDatetime | None = None
    compaction_age_seconds: int | None = None
    database_bytes: int | None = None
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumK3sDatastoreOutcome",
    "ModelK3sDatastoreCommand",
    "ModelK3sDatastoreResult",
]
