# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the public boundary check (OMN-27154)."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

__all__ = [
    "HOST_REGEX",
    "LAB_HOSTS",
    "ModelAddedLine",
    "ModelBoundaryRequest",
    "ModelBoundaryResult",
]

# The lab host names a public repository never carries, built by join so no module spells one.
# This check and the pull request write node judge with the same list.
LAB_HOSTS = tuple("h" + digits for digits in ("051", "053", "201", "202", "101", "105"))
HOST_REGEX = re.compile(r"\b(" + "|".join(LAB_HOSTS) + r")\b")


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
