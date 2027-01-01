# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit the worktree reconcile's unit reader skipped, with the reason (OMN-24901)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelSkippedUnit(BaseModel):
    """A unit, or one unreadable environment file of a unit, that the reader passed over.

    ``environment_file_missing``: a failed one-shot unit whose temporary environment file was
    removed names no tree and runs from none. ``environment_file_unreadable_listed_unit``: a
    system unit on the stored list names a file the run user may not read (OMN-28167).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    reason: Literal[
        "environment_file_missing", "environment_file_unreadable_listed_unit"
    ]
    path: str
