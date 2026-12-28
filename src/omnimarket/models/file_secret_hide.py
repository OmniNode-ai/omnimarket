# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One file's text before and after its secrets are hidden (OMN-28191).

Shared: a delegated model's file tools ask, and ``node_file_secret_hide_compute`` answers.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFileSecretHideRequest(BaseModel):
    """The text of one file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(repr=False)


class ModelFileSecretHideResult(BaseModel):
    """The text to show, or why the file is refused. The reason repeats nothing of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = ""
    refused: str = ""
