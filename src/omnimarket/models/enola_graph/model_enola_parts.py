# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the parts a set of files works with are defined, as file and line ranges (OMN-25556).

``node_enola_graph_effect`` makes the reading; the lane-brief context pack carries it.
A name the graph did not link has no range, and the reader of the pack reads it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelEnolaPart(BaseModel):
    """One first-party name one file imports, and its definition when the graph linked it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, description="Dotted, as imported.")
    imported_by: str = Field(min_length=1)
    path: str | None = Field(default=None, min_length=1)
    line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @property
    def linked(self) -> bool:
        return self.path is not None

    @model_validator(mode="after")
    def _a_range_is_whole_or_absent(self) -> ModelEnolaPart:
        if len({self.path is None, self.line is None, self.end_line is None}) != 1:
            raise ValueError(f"{self.name}: path, line and end_line come together")
        if (
            self.line is not None
            and self.end_line is not None
            and self.end_line < self.line
        ):
            raise ValueError(f"{self.name}: the range ends before it starts")
        return self


class ModelEnolaPartReading(BaseModel):
    """The parts of the named files at one commit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    sha: str = Field(min_length=1)
    files_read: tuple[str, ...] = ()
    files_unread: tuple[str, ...] = Field(
        default=(), description="Named files whose imports could not be read."
    )
    parts: tuple[ModelEnolaPart, ...] = ()


__all__ = ["ModelEnolaPart", "ModelEnolaPartReading"]
