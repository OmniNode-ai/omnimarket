# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook input and the binding it arrived under (OMN-18531)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, JsonValue

from omnimarket.models.claude_code_binding import (
    ModelAdditiveClientBinding,
    ModelClientBinding,
    ModelCompactionClientBinding,
    ModelSessionRecoveryClientBinding,
)


class ModelHookAdapterRequest(BaseModel):
    """What the adapter is given: the binding row and the hook JSON from stdin, nothing else."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    binding: (
        ModelAdditiveClientBinding
        | ModelSessionRecoveryClientBinding
        | ModelCompactionClientBinding
        | ModelClientBinding
    )
    hook_input: dict[str, JsonValue]
