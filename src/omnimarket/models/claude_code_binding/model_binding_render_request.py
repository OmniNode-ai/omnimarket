# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bindings and the installing host's maximum mode (OMN-18531)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.claude_code_binding.enum_client_max_mode import (
    EnumClientMaxMode,
)
from omnimarket.models.claude_code_binding.model_additive_client_binding import (
    ModelAdditiveClientBinding,
)
from omnimarket.models.claude_code_binding.model_client_binding import (
    ModelClientBinding,
)
from omnimarket.models.claude_code_binding.model_compaction_client_binding import (
    ModelCompactionClientBinding,
)
from omnimarket.models.claude_code_binding.model_session_recovery_client_binding import (
    ModelSessionRecoveryClientBinding,
)


class ModelBindingRenderRequest(BaseModel):
    """What a render needs: the rows and the host's client-section maximum."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bindings: tuple[
        ModelAdditiveClientBinding
        | ModelSessionRecoveryClientBinding
        | ModelCompactionClientBinding
        | ModelClientBinding,
        ...,
    ]
    max_mode: EnumClientMaxMode
