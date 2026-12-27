# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Result of the command topic reader check."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.command_topic_reader_check.model_command_topic_without_reader import (
    ModelCommandTopicWithoutReader,
)


class ModelCommandTopicReaderCheckResult(BaseModel):
    """One finding per command topic with no reader, ordered by topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[ModelCommandTopicWithoutReader, ...] = ()
