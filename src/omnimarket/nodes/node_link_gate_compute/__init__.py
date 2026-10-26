# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Packaged entry point for node_link_gate_compute."""

from .handlers import HandlerLinkGate
from .handlers.handler_link_gate import (
    ADMIT_MAX_LINK_LOSS_PCT,
    LINK_PING_COUNT,
    LINK_PING_INTERVAL_S,
    LINK_PING_TIMEOUT_S,
    parse_link_loss,
    ping_argv,
)
from .models import ModelLinkGateRequest, ModelLinkGateVerdict
from .node import NodeLinkGateCompute

__all__ = [
    "ADMIT_MAX_LINK_LOSS_PCT",
    "LINK_PING_COUNT",
    "LINK_PING_INTERVAL_S",
    "LINK_PING_TIMEOUT_S",
    "HandlerLinkGate",
    "ModelLinkGateRequest",
    "ModelLinkGateVerdict",
    "NodeLinkGateCompute",
    "parse_link_loss",
    "ping_argv",
]
