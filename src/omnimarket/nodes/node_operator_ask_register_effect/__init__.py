# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_operator_ask_register_effect: writes the operator ask rows the ask register decides (OMN-27725)."""

from omnimarket.nodes.node_operator_ask_register_effect.handlers.handler_operator_ask_register_write import (
    HandlerOperatorAskRegisterWrite,
)


class NodeOperatorAskRegisterEffect(HandlerOperatorAskRegisterWrite):
    """ONEX entrypoint for the operator ask writer."""


__all__ = ["HandlerOperatorAskRegisterWrite", "NodeOperatorAskRegisterEffect"]
