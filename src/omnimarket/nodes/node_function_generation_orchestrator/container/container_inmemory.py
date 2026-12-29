# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of the reducer the orchestrator folds through when none is injected (OMN-28423).

Exemplar: ``node_code_eval_trial_orchestrator/container/container_inmemory.py``.
"""

from __future__ import annotations

from omnimarket.nodes.node_function_generation_reducer.handlers import (
    HandlerFunctionGenerationReducer,
)


def bind_reducer() -> HandlerFunctionGenerationReducer:
    return HandlerFunctionGenerationReducer()


__all__ = ["bind_reducer"]
