# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One file's text before and after its secrets are hidden (OMN-28191).

Shared: a delegated model's file tools ask, and ``node_file_secret_hide_compute`` answers.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCheckTimeLimit(BaseModel):
    """When a check refuses the text, in time of the processor for its own thread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    most_seconds: float = Field(ge=0)
    #: What one question to a text is taken to need for each character of it.
    seconds_for_a_character: float = Field(ge=0)


class ModelFileSecretHideRequest(BaseModel):
    """The text of one file. It is refused when the check reaches the limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(repr=False)
    time_limit: ModelCheckTimeLimit


class ModelFileSecretHideResult(BaseModel):
    """The text to show, or why the file is refused. The reason repeats nothing of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = ""
    refused: str = ""
