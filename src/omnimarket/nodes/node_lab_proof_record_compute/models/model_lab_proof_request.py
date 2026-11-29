# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the Lab proof record node (OMN-19998)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLabProofRequest(BaseModel):
    """``write``: ``fields`` are the record's fields. ``check``: ``text`` is a PR body or comment, ``head`` the head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["write", "check"]
    text: str = ""
    head: str = ""
    fields: dict[str, str] = Field(default_factory=dict)


class ModelLabProofResult(BaseModel):
    """``code`` is 0 accepted, 65 refused; ``stdout`` the rendered record; ``stderr`` the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: int
    stdout: str = ""
    stderr: str = ""
