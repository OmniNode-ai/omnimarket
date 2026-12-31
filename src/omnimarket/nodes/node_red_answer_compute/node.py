# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative node entrypoint; routing is declared by contract."""

from omnimarket.nodes.node_red_answer_compute.handlers.handler_red_answer_compute import (
    HandlerRedAnswerCompute,
)


class NodeRedAnswerCompute(HandlerRedAnswerCompute):
    """Answer whether one failed check is answered by a later pending run."""
