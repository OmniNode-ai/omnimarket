# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gives the text of each file one model call was shown."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallResult,
)


@runtime_checkable
class ProtocolFilesRead(Protocol):
    """Gives the text of each file one model call was shown."""

    def handle(self, result: ModelLlmDelegationCallResult) -> tuple[str, ...]: ...
