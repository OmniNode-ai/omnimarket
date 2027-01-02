# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a brief claims and the refusal, if any, of those labels."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict


class ModelQueueProofFitRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    proves_line: re.Pattern[str]
    append_verb: str
    ticket: str
    quote: tuple[str, ...]
    named: tuple[str, ...]
    known: frozenset[str]
    own_lines: str


class ModelQueueProofFit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    refusal: str | None = None
