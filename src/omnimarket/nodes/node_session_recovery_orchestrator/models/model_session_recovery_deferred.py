# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the recovery orchestrator's deferred phase (OMN-27485)."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_LANE = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


class ModelSessionRecoveryDeferredRequest(BaseModel):
    """One deferred phase: the compaction it follows and where its units run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    compaction_id: str = Field(
        min_length=1,
        description="Identifies the compaction; the same id is the same MSG.",
    )
    session_lane: str = Field(pattern=_LANE)
    window_from: AwareDatetime
    compacted_at: AwareDatetime
    repo: str = Field(description="owner/name the unit agents start in.")
    commit_sha: str = Field(
        description="Pushed 40-hex commit the unit agents start at."
    )
    bus_lane: str = Field(description="Declared bus lane the work units travel on.")
    unit_model: str = Field(min_length=1, description="Model of each unit's agent.")
    workspace_root: str | None = None
    only_host: str | None = None


class ModelDeferredConfig(BaseModel):
    """The ``deferred`` section of the node contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    units: tuple[str, ...] = Field(min_length=1)
    deliver: Literal["ledger_msg_to_session_lane"]
    deliver_within_minutes: float = Field(gt=0)
    delivery_reserve_seconds: float = Field(gt=0)
    sender_lane: str = Field(pattern=_LANE)
    item_max_chars: int = Field(ge=20)
    max_items_per_unit: int = Field(ge=1)
    unit_briefs: dict[str, str]


class ModelDeferredUnitResult(BaseModel):
    """How one unit ended: its items, or the named failure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    status: Literal["ok", "failed"]
    items: tuple[str, ...] = ()
    failure: str = ""


class ModelSessionRecoveryDeferredResult(BaseModel):
    """The one MSG row and whether it was delivered in time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivered: bool
    within_deadline: bool
    msg_id: str
    row: str
    units: tuple[ModelDeferredUnitResult, ...]
    detail: str = ""
