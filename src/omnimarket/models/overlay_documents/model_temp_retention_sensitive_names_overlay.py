# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model of the ``temp_retention_sensitive_names`` record of the settings store (OMN-28167).

The temp retention pass keeps an entry when its own name, or any name inside it, holds one of these words. A record
replaces the node contract's default list whole; an empty list and a blank word are refused, so a record never turns
the rule off by saying nothing.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SensitiveWord = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ModelTempRetentionSensitiveNamesOverlay(BaseModel):
    """The ``temp_retention_sensitive_names`` record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name_words: tuple[SensitiveWord, ...] = Field(..., min_length=1)
