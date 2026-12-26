# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closers' exclusion list record (OMN-28273), shared by both closers (OMN-28270)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelSprintCloserExclusions(BaseModel):
    """The ``sprint_closer_exclusions`` overlay: the tickets a closer never sets Done.

    The key is required: a deployment that excludes nothing says so with an empty list.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    excluded_ticket_ids: tuple[str, ...]
