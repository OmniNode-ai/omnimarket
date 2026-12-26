# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the loop receipt records of a code job's size, parts and parent tests (OMN-28244)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeNodeKind,
    ModelCodeLimitReading,
    ModelSizeOfWork,
)
from omnimarket.models.model_delegation_split_recombine import ModelCodeJoinRefusal


class ModelCodeJobPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit_id: str
    node_kind: EnumCodeNodeKind | None
    path: str
    owned_names: tuple[str, ...]
    expected_answer_tokens: int
    turn: int | None = None
    called_at_ms: int | None = None
    first_called_at_ms: int | None = None


class ModelCodeJobSplit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["split", "not_needed", "not_decomposable", "not_run"]
    reason: str = ""
    planned_at_ms: int = 0
    planned_before_turn: int = 1
    parts: list[ModelCodeJobPart] = Field(default_factory=list)


class ModelCodeJobJoin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["joined", "refused", "not_run"] = "not_run"
    #: The refusals of the first join, when a part was asked again.
    first_refusals: tuple[ModelCodeJoinRefusal, ...] = ()
    refusals: tuple[ModelCodeJoinRefusal, ...] = ()


class ModelCodeJobCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: str


class ModelCodeJobRecord(BaseModel):
    """One job's record. ``parent_checks`` are the declared checks on the whole job:
    on the joined result of a split job, else the loop's last check round."""

    model_config = ConfigDict(extra="forbid")

    size_of_work: ModelSizeOfWork | None
    size_reason: str = ""
    limit: ModelCodeLimitReading
    fit: EnumCodeFit
    split: ModelCodeJobSplit
    join: ModelCodeJobJoin = Field(default_factory=ModelCodeJobJoin)
    parent_checks: list[ModelCodeJobCheck] = Field(default_factory=list)


__all__ = [
    "ModelCodeJobCheck",
    "ModelCodeJobJoin",
    "ModelCodeJobPart",
    "ModelCodeJobRecord",
    "ModelCodeJobSplit",
]
