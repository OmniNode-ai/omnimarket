# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request's old place. It is shared, so it is in ``omnimarket.models`` (OMN-28737)."""

from __future__ import annotations

from omnimarket.models.model_model_setup_request import (
    ModelModelSetupRequest as ModelModelSetupRequest,
)
from omnimarket.models.model_model_setup_request import ModelProvider as ModelProvider

__all__ = ["ModelModelSetupRequest", "ModelProvider"]
