# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, policy and verdict of the node shape ratchet (OMN-27106)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumShapeRule(StrEnum):
    """One rule, one committed list."""

    COMPUTE_REDUCER_OUTSIDE_WORK = "compute_reducer_outside_work"
    REDUCER_SENDS_COMMAND = "reducer_sends_command"
    ORCHESTRATOR_STATE_IO = "orchestrator_state_io"
    ORCHESTRATOR_OUTSIDE_WORK = "orchestrator_outside_work"
    NODE_KIND_UNREADABLE = "node_kind_unreadable"
    SCENARIO_DEBT = "scenario_debt"


class ModelShapeRatchetPolicy(BaseModel):
    """The ``config.shape_ratchet`` block of the node's contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    nodes_dir: str = Field(min_length=1)
    list_dir: str = Field(min_length=1)
    lists: dict[EnumShapeRule, str]
    orchestrator_excluded_rules: tuple[str, ...]
    type_only_callees: tuple[str, ...]
    type_only_imports: tuple[str, ...]
    type_only_names: dict[str, tuple[str, ...]]


class ModelShapeRatchetRequest(BaseModel):
    """Judge one checkout; ``write_lists`` creates a missing list and only ever shrinks an existing one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: str = Field(min_length=1)
    base_list_dir: str | None = None
    write_lists: bool = False


class ModelShapeRatchetList(BaseModel):
    """The judgement of one rule against its list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: EnumShapeRule
    found: int = Field(ge=0)
    listed: int = Field(ge=0)
    new: tuple[str, ...] = ()
    stale: tuple[str, ...] = ()
    raised: tuple[str, ...] = ()


class ModelShapeRatchetVerdict(BaseModel):
    """Whether every list holds. ``errors`` are inputs that could not be judged and always fail."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    files_read: int = Field(ge=0)
    lists: tuple[ModelShapeRatchetList, ...]
    errors: tuple[str, ...] = ()
    written: tuple[str, ...] = ()
