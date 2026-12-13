# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OpenRouter's routers (OMN-26620 AC111).

An id under ``openrouter/`` (``openrouter/free``, ``openrouter/auto`` and the
others OpenRouter lists) is a router: OpenRouter hands the task to a model of
its own choosing, so the answer always names another model. Only a router may
answer from a model other than the one asked for; every other model keeps
MODEL-OR-REFUSE (OMN-20844). omnibase_infra's ``onex delegate`` keeps the same
rule (``is_openrouter_router`` in its cli_delegate).
"""

from __future__ import annotations

#: The router that picks among OpenRouter's free models.
FREE_ROUTER = "openrouter/free"

_PREFIX = "openrouter/"


def is_openrouter_router(model_id: str) -> bool:
    """Whether ``model_id`` is one of OpenRouter's routers."""
    return model_id.startswith(_PREFIX) and len(model_id) > len(_PREFIX)
