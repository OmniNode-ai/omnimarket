# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounds of the cheapest rung of the engine ladder (OMN-28945)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelEngineRungBounds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # The rung's work is done by the engine of its own name, not by its host engine.
    own_engine: bool = False
    # The lane kinds tries and then apply to; any other kind goes one rung up after one failure.
    bounded_kinds: tuple[str, ...] = ()
    tries: int = Field(default=1, ge=1)
    # The rung after the last failed try.
    then: str = Field(min_length=1)
