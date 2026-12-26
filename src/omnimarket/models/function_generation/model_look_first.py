# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one part of a generation contract decided before any code is written (OMN-28527).

A part is reused, composed from present functions, extended or new. ``found`` holds the nodes the search for an
existing part showed; each needs a written reason in ``answers``. A use wires one function of the part to a
present module-level function of a node, so no model is asked for it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

_NODE = r"^node_[a-z0-9_]+$"
_NAME = r"^[a-z_][a-z0-9_]*$"
_DOTTED = r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$"


class EnumPartDecision(StrEnum):
    REUSE = "reuse"
    COMPOSE = "compose"
    EXTEND = "extend"
    NEW = "new"


class ModelFindAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(pattern=_NODE)
    reason: str


class ModelUse(BaseModel):
    """One function of the part and the present function it stands for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    function: str = Field(pattern=_NAME)
    node: str = Field(pattern=_NODE)
    module: str = Field(pattern=_DOTTED, description="The module inside the node.")
    name: str = Field(pattern=_NAME)

    def import_line(self) -> str:
        return f"from omnimarket.nodes.{self.node}.{self.module} import {self.name} as _reused"


class ModelPartDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: EnumPartDecision
    found: tuple[str, ...]
    answers: tuple[ModelFindAnswer, ...] = ()
    uses: tuple[ModelUse, ...] = ()


__all__ = [
    "EnumPartDecision",
    "ModelFindAnswer",
    "ModelPartDecision",
    "ModelUse",
]
