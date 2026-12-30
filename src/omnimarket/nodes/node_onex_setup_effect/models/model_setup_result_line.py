# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts of a finished task and the room for them, and what one line says of them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__ = [
    "ModelSetupResultLine",
    "ModelSetupResultLinePart",
    "ModelSetupResultLineSaid",
]


class ModelSetupResultLine(BaseModel):
    """The facts, as the card shows them; "" for one that is not known."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    width: int
    model: str = ""
    tokens: str = ""
    seconds: float | None = None
    #: The amount; "" when nobody measured it.
    cost: str = ""
    cost_colour: str
    saved: str = ""
    saved_colour: str
    #: Where the text went, in the usual words.
    place: str = ""
    run: str = ""


class ModelSetupResultLinePart(BaseModel):
    """One fact on the line, in words, and the role of its colour."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    words: str
    colour: str


class ModelSetupResultLineSaid(BaseModel):
    """What the line says, from left to right."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    parts: tuple[ModelSetupResultLinePart, ...]
