# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reading of the cause of a failed job (OMN-28587).

A closing TERMINAL is one reader's evidence, not a poll: the cells that may name
a cause are read in a fixed priority, the ones that agree on one cause give one
named reading, and the ones that disagree give no cause at all rather than the
first or the loudest.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

__all__ = ["EnumClosingCauseState", "ModelClosingCause"]


class EnumClosingCauseState(StrEnum):
    """What the reader could say about the cause of a failed job."""

    NAMED = "named"
    AMBIGUOUS = "ambiguous"
    CANNOT_TELL = "cannot-tell"


class ModelClosingCause(BaseModel):
    """One reading of a closing row's cause cells.

    ``cause`` is the text before normalisation, ``label`` the comparable form and
    ``repair_key`` the key a repair is matched on. Only a NAMED reading has a
    source cell, a cause text or a repair key: an ambiguous or unreadable row
    names no cause, so it must not be filed under one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumClosingCauseState
    label: str = ""
    source_cell: str = ""
    cause: str = ""
    repair_key: str = ""
