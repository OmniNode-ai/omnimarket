# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A sign-in that failed and the line that says it (OMN-27629)."""

from __future__ import annotations

from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)

__all__ = ["ModelSignInFailure", "ModelSignInFailureRequest"]


class ModelSignInFailureRequest(BaseModel):
    """The error, and for a sign-in with an API key the environment the key was for."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    error: ModelOnexError
    key_for: ModelSignInEnvironment | None = None


class ModelSignInFailure(BaseModel):
    """The one line to show."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: str
