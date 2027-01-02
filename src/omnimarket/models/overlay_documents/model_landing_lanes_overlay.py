# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model of the ``node_operator_access_mode_effect`` record of the settings store (OMN-19856).

The landing verb guard reads it from the host's store snapshot. The list lives only in the store.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingLanesOverlay(BaseModel):
    """The lanes that may run the guarded gh verbs; an empty list admits none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # A lane name, or ``orchestrator-session`` for the operator's session that ran session start.
    landing_lanes: tuple[str, ...] = Field(default=())
