# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a repeated deterministic floor is evidence against the task class (OMN-18831).

One model failing the same required form rules twice says something about that
model, not about the class. Two different models failing them does. The bus
orchestrator and the local dispatch port both ask here.
"""

from __future__ import annotations

from collections.abc import Iterable

from omnimarket.handlers.routing.delegation_backend_resolution import (
    load_bifrost_backends,
)


def second_model_confirms_floor(
    current_model: str, earlier_models: Iterable[str]
) -> bool:
    """True when an earlier attempt that failed the floor ran a different model."""
    return any(earlier != current_model for earlier in earlier_models)


def backend_refs_serving_model(model_id: str) -> frozenset[str]:
    """Every bound backend whose model is ``model_id``.

    A caller that must move to a different model excludes all of them: the same
    model on another host is not a second model.
    """
    if not model_id:
        return frozenset()
    return frozenset(
        str(backend["backend_id"])
        for backend in load_bifrost_backends(announce=False)
        if backend.get("model_name") == model_id
    )
