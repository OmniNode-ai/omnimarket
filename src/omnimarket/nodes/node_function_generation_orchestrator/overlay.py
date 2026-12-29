# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored limits of the generation loop, read from the injected settings store and held nowhere else.

An unread value is None, which the reducer refuses the run on. Exemplar:
``node_delegation_completion_rate_effect/overlay.py``.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)

NODE_NAME = "node_function_generation_orchestrator"


def load_limits(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME, ModelFunctionGenerationOverlay, environ, store=store
        )
    except NodeOverlayError:
        return None


__all__ = ["NODE_NAME", "load_limits"]
