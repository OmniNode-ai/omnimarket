# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the compaction restore quote-recall measurement (OMN-27492)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumRestoreStatus(StrEnum):
    MEASURED = "measured"
    NO_CANDIDATES = "no_candidates"
    INCOMPLETE = "incomplete"


class ModelCompactionRestoreOverlay(_Frozen):
    """The contract's ``config.compaction_restore`` values, resolved by the caller."""

    candidate_window_days: int = Field(gt=0)
    baseline_survival_share: float = Field(ge=0, le=1)


class ModelCompactionRestoreLedgerRow(_Frozen):
    row_type: str
    stamped_at: AwareDatetime
    text: str


class ModelCompactionRestoredEvent(_Frozen):
    """What one session-compaction-restored event injected."""

    session_id: str
    restored_at: AwareDatetime
    injected_text: str


class ModelCompactionRestoreRequest(_Frozen):
    """One compaction's inputs. ``None`` means an input is missing; empty means empty."""

    session_id: str
    compaction_id: str
    compacted_at: AwareDatetime
    overlay: ModelCompactionRestoreOverlay
    ledger_read_through: AwareDatetime | None = None
    ledger_rows: tuple[ModelCompactionRestoreLedgerRow, ...] = ()
    precompact_records: tuple[dict[str, JsonValue], ...] | None = None
    compact_records: tuple[dict[str, JsonValue], ...] | None = None
    previous_restore_injected_text: str | None = None
    restored: ModelCompactionRestoredEvent | None = None
    # Added by the hook emit path to every journalled payload; the measure reads none.
    correlation_id: str | None = None
    causation_id: str | None = None
    emitted_at: str | None = None
    entity_id: str | None = None
    schema_version: str | None = None
    hook_fired_at: str | None = None


class ModelCompactionRestoreMeasured(_Frozen):
    session_id: str
    compaction_id: str
    compacted_at: AwareDatetime
    status: EnumRestoreStatus
    reading: str
    candidate_window_days: int
    candidates_total: int | None = None
    candidates_found: int | None = None
    share: float | None = Field(default=None, ge=0, le=1)
    native_share: float | None = Field(default=None, ge=0, le=1)
    baseline_share: float


__all__ = [
    "EnumRestoreStatus",
    "ModelCompactionRestoreLedgerRow",
    "ModelCompactionRestoreMeasured",
    "ModelCompactionRestoreOverlay",
    "ModelCompactionRestoreRequest",
    "ModelCompactionRestoredEvent",
]
