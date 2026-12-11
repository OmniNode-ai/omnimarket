# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load the deployment binding; an absent overlay refuses dispatch."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)

from .models.model_lane_dispatch_effect import ModelLaneDispatchOverlay

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_FILE_ENV = "LANE_DISPATCH_OVERLAY_PATH"


def load_dispatch_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelLaneDispatchOverlay:
    """The lane_dispatch overlay: the settings store first, then ``LANE_DISPATCH_OVERLAY_PATH``, else the declared roots.

    ``store`` defaults to the store the process's declared source names; a process that declares none keeps the file.
    """
    env = os.environ if environ is None else environ
    if store is None:
        store = resolve_declared_overlay_store(env)
    return load_structured_overlay(
        "lane_dispatch",
        ModelLaneDispatchOverlay,
        env,
        file_env=OVERLAY_FILE_ENV,
        store=store,
    )
