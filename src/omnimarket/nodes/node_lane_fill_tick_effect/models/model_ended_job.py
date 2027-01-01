# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for reading one ended job's rows."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelEndedJobRows(BaseModel):
    model_config = ConfigDict(frozen=True)

    rows: tuple[dict[str, str], ...] = Field(
        default_factory=tuple,
        description="The cells of each row, oldest first; raw_row holds the row as it stands.",
    )
    loads: tuple[tuple[str, str], ...] = Field(
        default_factory=tuple,
        description="The kept loads of the line: when each was made and the mark of its text.",
    )
    newest_load: str = Field(
        default="", description="The newest load of the line, its text kept or not."
    )


class ModelEndedJobReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    changed_nothing: bool = False
    needs_split: bool = False
