# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict-base update slot of one landing tick: what it reads, the rows it leaves and the record the next tick reads.

The request carries the decision's actions, the strict plan's answer, the outcomes the GitHub landing effect returned for the
actions it performed, the live read of each PR and the base settings read. The result is the turn of each update, the
decision-log rows of the update-branch actions, the decision records with the deferred heads released, and the strict-slot
record that the next tick reads from the store.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelSlotAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(min_length=1)
    subject: str = Field(min_length=1, description="owner/repo#n")
    head_sha: str | None = None


class ModelSlotEntry(BaseModel):
    """One PR's strict-slot record: the update it was given and how its fresh heads fared."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    from_head: str | None = Field(default=None, alias="from")
    fresh: tuple[str, ...] = ()
    strikes: tuple[str, ...] = ()
    yielded: str | None = None
    pending: dict[str, str] | None = None
    updated_at: str | None = None
    at: str | None = None


class ModelSlotPlan(BaseModel):
    """The strict plan's answer, as this node reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_of: dict[int, str] = Field(default_factory=dict)
    deferred_updates: dict[int, str] = Field(default_factory=dict)
    held: dict[int, str] = Field(default_factory=dict)
    holding: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    details: dict[int, str] = Field(default_factory=dict)
    fixes: dict[str, str] = Field(default_factory=dict)
    order: tuple[int, ...] = ()
    yielded: tuple[str, ...] = Field(
        default=(), description="The watcher keys that yield the update slot."
    )
    slot: dict[str, ModelSlotEntry] = Field(default_factory=dict)


class ModelSlotOutcome(BaseModel):
    """What the GitHub landing effect answered for one action."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: str = Field(min_length=1)
    detail: str = ""


class ModelSlotLive(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str = ""
    base: str = ""
    rollup: str = ""
    state: str = "OPEN"
    merge_state: str = ""
    mergeable: str = ""


class ModelSlotDecisionRecord(BaseModel):
    """The decision's next-state record of one PR: the heads the node already chose to update."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str
    update_heads: tuple[str, ...] = ()


class ModelSlotRow(BaseModel):
    """One decision-log row of an update-branch action."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str
    head_sha: str | None
    lease_id: str | None = None
    outcome: str
    detail: str
    strict_deferred: bool = False
    strict_base: str | None = None


class ModelStrictSlotRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: datetime
    row_detail_chars: int = Field(
        ge=1,
        description="How long a decision-log row's detail may be, read from the landing overlay.",
    )
    actions: tuple[ModelSlotAction, ...] = ()
    plan: ModelSlotPlan = Field(default_factory=ModelSlotPlan)
    results: dict[int, ModelSlotOutcome] = Field(
        default_factory=dict,
        description="Per action index, the effect's outcome for each merge or update the tick performed.",
    )
    landed_fixes: tuple[str, ...] = ()
    gated_fixes: tuple[str, ...] = ()
    live: dict[str, ModelSlotLive] = Field(default_factory=dict)
    strict_of: dict[str, bool | None] = Field(default_factory=dict)
    tips: dict[str, str] = Field(default_factory=dict)
    contains_base: dict[str, bool | None] = Field(default_factory=dict)
    records: tuple[ModelSlotDecisionRecord, ...] = ()
    cap: int = Field(default=1, ge=0, description="Updates per strict base per tick.")

    @field_validator("now")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return value


class ModelStrictSlotResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    turns: dict[int, str]
    rows: tuple[ModelSlotRow, ...]
    deferred_updates: dict[int, str]
    released_records: tuple[ModelSlotDecisionRecord, ...]
    slot_record: dict[str, ModelSlotEntry]
    strict_behind: dict[str, str]


__all__: list[str] = [
    "ModelSlotAction",
    "ModelSlotDecisionRecord",
    "ModelSlotEntry",
    "ModelSlotLive",
    "ModelSlotOutcome",
    "ModelSlotPlan",
    "ModelSlotRow",
    "ModelStrictSlotRequest",
    "ModelStrictSlotResult",
]
