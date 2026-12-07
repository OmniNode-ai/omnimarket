# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the hook cloud sender reads its settings (OMN-27000): the settings store first.

The store's current document of ``hook_cloud_capture`` (written by ``onex settings set``) is the value of
record. When the store cannot be read (the lab bus is down) the sender keeps the last document it read;
before it has read one, it takes the overlay file under ``ONEX_SKILL_OVERLAY_ROOTS``, which every
``settings set`` rewrites as the next bootstrap. With neither, the route is off.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import find_node_overlay
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    HOOK_CLOUD_CAPTURE_OVERLAY_ID,
    ModelHookCloudCaptureOverlay,
)

logger = logging.getLogger(__name__)

DocumentReader = Callable[[], Mapping[str, Any] | None]


class HookCloudSettingsSource:
    """Store first, then the last document read, then the bootstrap file, then off."""

    def __init__(
        self, store_document: DocumentReader, bootstrap_document: DocumentReader
    ) -> None:
        self._store_document = store_document
        self._bootstrap_document = bootstrap_document
        self._last: ModelHookCloudCaptureOverlay | None = None
        self.source = "none"

    def read(self) -> ModelHookCloudCaptureOverlay:
        try:
            document = self._store_document()
        except Exception as exc:  # the store's own errors are not typed across backends
            logger.warning("settings store unreadable: %s", type(exc).__name__)
            document = None
        else:
            if document is not None:
                try:
                    self._last = ModelHookCloudCaptureOverlay.model_validate(document)
                    self.source = "store"
                    return self._last
                except ValidationError as exc:
                    logger.error(
                        "store document of %s is invalid: %s",
                        HOOK_CLOUD_CAPTURE_OVERLAY_ID,
                        exc.errors()[:3],
                    )
        if self._last is not None:
            self.source = "last-read"
            return self._last
        bootstrap = self._bootstrap_document()
        if bootstrap is not None:
            self.source = "bootstrap-file"
            return ModelHookCloudCaptureOverlay.model_validate(bootstrap)
        self.source = "none"
        return ModelHookCloudCaptureOverlay()


def bootstrap_file_document(
    environ: Mapping[str, str] | None = None,
) -> Mapping[str, Any] | None:
    path = find_node_overlay(HOOK_CLOUD_CAPTURE_OVERLAY_ID, environ)
    if path is None:
        return None
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def live_store_document() -> Mapping[str, Any] | None:
    """The store's current document, read the way ``onex settings get`` reads it (the snapshot topic)."""
    from omnimarket.handlers.node_overlay_reader import load_structured_overlay
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )
    from omnimarket.handlers.overlay_store.store_bus_snapshot import (
        BusSnapshotOverlayStore,
    )
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        LOADER_NODE,
        _contract,
    )

    contract = _contract()
    overlay = load_structured_overlay(
        LOADER_NODE, ModelOverlayStoreLoadOverlay, os.environ
    )

    def open_bus() -> Any:
        return open_lane_bus(
            bus=overlay.bus,
            lane=None
            if overlay.kafka_bootstrap or overlay.bus == "inmemory"
            else overlay.bus_lane,
            kafka_bootstrap=overlay.kafka_bootstrap,
            root=workspace_root(os.environ),
        )

    store = BusSnapshotOverlayStore(
        open_bus=open_bus,
        topic=contract["snapshot_read"]["topic"],
        group_prefix=contract["config"]["group_prefix"],
        window_s=float(contract["config"]["read_window_s"]),
    )
    record = asyncio.run(store.read_current(HOOK_CLOUD_CAPTURE_OVERLAY_ID))
    if record is None:
        return None
    document = record.get("document")
    return document if isinstance(document, dict) else None


__all__ = [
    "HookCloudSettingsSource",
    "bootstrap_file_document",
    "live_store_document",
]
