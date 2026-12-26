# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of the selection policy the loop asks (OMN-13651).

Exemplar: ``node_capsule_effectiveness_feedback_reducer/container``. The loop holds no selection rule of its own.
"""

from __future__ import annotations

from omnimarket.nodes.node_context_selection_policy_compute.handlers.handler_context_selection_policy import (
    HandlerContextSelectionPolicy,
)


def bind_selection_policy() -> HandlerContextSelectionPolicy:
    return HandlerContextSelectionPolicy()


__all__ = ["bind_selection_policy"]
