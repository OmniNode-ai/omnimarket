# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the public boundary check (OMN-27154)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__ = ["ModelAddedLine", "ModelBoundaryRequest", "ModelBoundaryResult"]


class ModelAddedLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str  # repository-relative path of a tracked text file
    text: str  # one line the change adds to it


class ModelBoundaryRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    added_lines: tuple[ModelAddedLine, ...] = ()  # lines the change adds
    added_node_names: tuple[
        str, ...
    ] = ()  # node packages the change adds; a name alone is never judged


class ModelBoundaryResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    violations: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.violations
