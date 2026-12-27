# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored settings of the search, read from the injected settings store and held nowhere else (OMN-28637).

An unread value is None, on which the reader reads nothing and says why.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)

NODE_NAME = "node_function_generation_open_run_read_effect"


def load_search_settings(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationOpenRunsOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME,
            ModelFunctionGenerationOpenRunsOverlay,
            environ,
            store=store,
        )
    except NodeOverlayError:
        return None


__all__ = ["NODE_NAME", "load_search_settings"]
