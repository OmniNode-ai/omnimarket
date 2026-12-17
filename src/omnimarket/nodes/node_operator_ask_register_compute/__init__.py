# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operator ask register compute node (OMN-27725)."""

from omnimarket.nodes.node_operator_ask_register_compute.handlers.handler_operator_ask_register import (
    HandlerOperatorAskRegister,
)


class NodeOperatorAskRegisterCompute(HandlerOperatorAskRegister):
    """ONEX entrypoint for the operator ask register."""


__all__ = ["HandlerOperatorAskRegister", "NodeOperatorAskRegisterCompute"]
