# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ci_red_decision_train_effect: train and calibrate the red-check decision model on a lab GPU."""

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers.handler_ci_red_decision_train import (
    HandlerCiRedDecisionTrain,
)


class NodeCiRedDecisionTrainEffect(HandlerCiRedDecisionTrain):
    """ONEX entry-point wrapper for HandlerCiRedDecisionTrain."""


__all__ = ["HandlerCiRedDecisionTrain", "NodeCiRedDecisionTrainEffect"]
