# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored K of the reuse search, read by the caller of the pure search. Unread is None, which refuses."""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
)
from omnimarket.models.overlay_documents.model_reuse_search_overlay import (
    ModelReuseSearchOverlay,
)

NODE_NAME = "node_tool_reuse_matcher_compute"


def load_search_k(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int | None:
    try:
        return load_store_setting(
            NODE_NAME, ModelReuseSearchOverlay, environ, store=store
        ).max_candidates
    except NodeOverlayError:
        return None


__all__ = ["NODE_NAME", "load_search_k"]
