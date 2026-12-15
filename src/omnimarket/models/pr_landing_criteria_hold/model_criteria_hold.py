# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the landing criteria hold reads and answers (OMN-27677)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelCriteriaDriftEntry(BaseModel):
    """One drifted criterion of one ticket, as the criteria check reported it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    contract_path: str = ""
    kind: str
    label: str
    item_ids: tuple[str, ...] = ()
    pinned: bool = False


class ModelCriteriaHoldRow(BaseModel):
    """One controller row of the criteria hold: its kind, outcome and the drift it names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    outcome: str
    subject: str
    head_sha: str
    base: str
    merge_base: str | None = None
    criteria_drift: tuple[ModelCriteriaDriftEntry, ...]
    detail: str


class ModelCriteriaHoldInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    short: str = Field(description="The pull request short key, repo#number.")
    head_sha: str
    base_key: str
    subject: str
    blocked: str = Field(
        description="The criteria check's hold reason, empty when it let the merge go."
    )
    check_result: dict[str, Any] = Field(
        description="The criteria check node's result, read for its drift entries."
    )
    merge_base: str | None = Field(
        default=None,
        description="Merge base of the head and the base tip; None when unread.",
    )
    head_contracts: dict[str, dict[str, Any] | None] = Field(
        default_factory=dict,
        description="Per ticket, contracts/<ticket>.yaml parsed at the head; None when unread.",
    )
    base_contracts: dict[str, dict[str, Any] | None] = Field(
        default_factory=dict, description="The same at the merge base."
    )


class ModelCriteriaHoldResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hold: str = Field(description="Why the merge does not go now, empty when it does.")
    drift: tuple[ModelCriteriaDriftEntry, ...] = ()
    rows: tuple[ModelCriteriaHoldRow, ...] = ()


__all__: list[str] = [
    "ModelCriteriaDriftEntry",
    "ModelCriteriaHoldInput",
    "ModelCriteriaHoldResult",
    "ModelCriteriaHoldRow",
]
