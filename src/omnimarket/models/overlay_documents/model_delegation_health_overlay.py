# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the delegation health overlay through.

``required_local_model`` is the local model the delegation routing document names under the operator ruling: the first
ordinary rung of the required tier must name it, and ``read_ruled_model`` in the local rung ruling tick reads it from this
document. A model name is a setting, never a contract literal. No secret lives here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr


class ModelDelegationHealthOverlay(BaseModel):
    """The ``node_delegation_health_compute`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    schema_version: StrictInt = Field(default=1, ge=1)
    required_local_model: Annotated[StrictStr, Field(min_length=1, pattern=r"\S")]
    # OMN-18925: the model failure share alarm. No default: without all four the share part reads UNREADABLE.
    model_failure_share_percent: StrictInt | None = Field(default=None, ge=1, le=100)
    model_failure_min_attempts: StrictInt | None = Field(default=None, ge=1)
    model_failure_window_minutes: StrictInt | None = Field(default=None, ge=1)
    model_failure_row_limit: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelDelegationHealthOverlay"]
