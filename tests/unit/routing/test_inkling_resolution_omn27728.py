# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27728: resolution picks an Inkling backend the overlay lists for the class.

The routing overlay can add a backend serving Inkling-2-Mini with a ``lead``
placement naming the task classes it takes first (OMN-23329). The resolver used
to read only top-level ``capabilities``/``use_for``, so the contract-order rung
(``local-coder``) always won and no delegation decision ever named Inkling.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_delegation_backend,
)

pytestmark = pytest.mark.unit

_INKLING = "Inkling-2-Mini"


def _rung(backend_id: str, model: str, port: int, **extra: Any) -> dict[str, Any]:
    return {
        "backend_id": backend_id,
        "provider": "local",
        "tier": "local",
        "endpoint_url": f"http://198.51.100.10:{port}/v1/chat/completions",
        "model_name": model,
        "max_tokens": 4096,
        "timeout_ms": 60000,
        "capabilities": ["code_generation", "documentation"],
        **extra,
    }


def _backends(lead_classes: list[str]) -> list[dict[str, Any]]:
    return [
        _rung("local-coder", "vendor-model-y", 8000),
        _rung(
            "local-inkling",
            _INKLING,
            8111,
            placement={
                "tier": "local",
                "mode": "lead",
                "max_context_tokens": 65536,
                "use_for": lead_classes,
            },
        ),
    ]


def test_overlay_listing_inkling_for_the_class_resolves_to_inkling() -> None:
    route = resolve_delegation_backend(
        "code_generation", backends=_backends(["code_generation"])
    )
    assert route.model_id == _INKLING
    assert route.backend_id == "local-inkling"


def test_overlay_not_listing_inkling_for_the_class_never_resolves_to_it() -> None:
    route = resolve_delegation_backend(
        "documentation", backends=_backends(["code_generation"])
    )
    assert route.model_id != _INKLING
    assert route.backend_id == "local-coder"
