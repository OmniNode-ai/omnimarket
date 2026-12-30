# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_build_delegation_checks (OMN-26621), read from the injected settings store (OMN-27465).

The store's record comes first and the model's own defaults second; no overlay file, root or clone is opened. The package
ships ``overlay.example.yaml`` with the tested defaults.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.overlay_documents.model_build_delegation_checks_overlay import (
    ModelBuildDelegationChecksOverlay,
)

NODE_NAME = "node_build_delegation_checks"


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelBuildDelegationChecksOverlay:
    """The settings store's overlay; with none served, the model's defaults, which name no owner (an alarm is then refused)."""
    return load_store_setting(
        NODE_NAME,
        ModelBuildDelegationChecksOverlay,
        environ,
        store=store,
        default=ModelBuildDelegationChecksOverlay(),
    )


__all__ = ["NODE_NAME", "load_overlay"]
