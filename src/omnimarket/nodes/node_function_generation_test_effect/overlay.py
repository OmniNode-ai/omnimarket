# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored test time limit, read from the injected settings store and held nowhere else (OMN-28423).

An unread value is None, on which the runner answers that the tests never ran.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)

NODE_NAME = "node_function_generation_test_effect"


def load_time_limit(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationTestOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME, ModelFunctionGenerationTestOverlay, environ, store=store
        )
    except NodeOverlayError:
        return None


__all__ = ["NODE_NAME", "load_time_limit"]
