# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The SessionStart recovery row of the hook adapter contract (OMN-27486, plan task RC.8)."""

from __future__ import annotations

from typing import Literal

from omnibase_core.models.claude_code_binding import ModelClientBinding
from pydantic import Field

from omnimarket.models.claude_code_binding.enum_binding_kind import EnumBindingKind


class ModelSessionRecoveryClientBinding(ModelClientBinding):
    """An additive row that injects the recovery block, or one line naming why it could not.

    ``matcher_tool`` carries the SessionStart source the row answers. ``deadline_ms`` is the
    wait on the orchestrator; an overlay may replace it.
    """

    kind: Literal[EnumBindingKind.ADDITIVE] = EnumBindingKind.ADDITIVE
    matcher_tool: str = Field(min_length=1, description="The SessionStart source.")
    block_marker: str = Field(min_length=1, description="First line of the block.")
    failure_line: str = Field(
        min_length=1,
        description="The one line injected when no block arrives; holds {reason}.",
    )
