# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request of the command topic reader check."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.command_topic_reader_check.model_command_topic_facts import (
    ModelCommandTopicFacts,
)


class ModelCommandTopicReaderCheckRequest(BaseModel):
    """The facts of every topic to be judged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topics: tuple[ModelCommandTopicFacts, ...]
