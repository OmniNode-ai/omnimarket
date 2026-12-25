# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of a pinned Claude API backend call: the one model caller, behind its credit guard (OMN-27099)."""

from __future__ import annotations

from omnimarket.nodes.node_llm_delegation_call_effect import (
    HandlerClaudeApiBackendCall,
    HandlerLlmDelegationCall,
)
from omnimarket.protocols.protocol_claude_api_backend_call import (
    ProtocolClaudeApiBackendCall,
)
from omnimarket.protocols.protocol_harness_backend_call import (
    ProtocolHarnessAnswerGate,
    ProtocolHarnessCostSink,
)


def bind_claude_api_call(
    *, gate: ProtocolHarnessAnswerGate, cost_sink: ProtocolHarnessCostSink
) -> ProtocolClaudeApiBackendCall:
    return HandlerClaudeApiBackendCall(
        gate=gate, cost_sink=cost_sink, call=HandlerLlmDelegationCall()
    )


__all__ = ["bind_claude_api_call"]
