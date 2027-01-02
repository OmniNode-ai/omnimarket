# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the stateless proof handler once for queue intake."""

from __future__ import annotations

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_proof_fit import (
    HandlerQueueProofFit,
)

QUEUE_PROOF_FIT = HandlerQueueProofFit()
