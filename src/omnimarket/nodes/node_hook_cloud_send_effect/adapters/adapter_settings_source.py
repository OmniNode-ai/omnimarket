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
from datetime import UTC, datetime
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.node_overlay_reader import find_node_overlay
from omnimarket.handlers.overlay_store.store_bus_snapshot import (
    BusSnapshotOverlayStore,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    HOOK_CLOUD_CAPTURE_OVERLAY_ID,
    ModelHookCloudCaptureOverlay,
)

logger = logging.getLogger(__name__)

DocumentReader = Callable[[], Mapping[str, Any] | None]


class SettingsSource[SettingsT: BaseModel]:
    """Store first, then the last document read, then the bootstrap file, then the model's defaults.

    The lab forwarder (node_hook_cloud_forward_effect) reads its own overlay, and the route of this one,
    through the same order."""

    def __init__(
        self,
        store_document: DocumentReader,
        bootstrap_document: DocumentReader,
        model: type[SettingsT],
        overlay_id: str,
    ) -> None:
        self._store_document = store_document
        self._bootstrap_document = bootstrap_document
        self._model = model
        self._overlay_id = overlay_id
        self._last: SettingsT | None = None
        self.source = "none"

    def read(self) -> SettingsT:
        try:
            document = self._store_document()
        except Exception as exc:  # the store's own errors are not typed across backends
            logger.warning("settings store unreadable: %s", type(exc).__name__)
        else:
            if document is not None:
                try:
                    self._last = self._model.model_validate(document)
                    self.source = "store"
                    return self._last
                except ValidationError as exc:
                    logger.error(
                        "store document of %s is invalid: %s",
                        self._overlay_id,
                        exc.errors()[:3],
                    )
        if self._last is not None:
            self.source = "last-read"
            return self._last
        bootstrap = self._bootstrap_document()
        if bootstrap is not None:
            self.source = "bootstrap-file"
            return self._model.model_validate(bootstrap)
        self.source = "none"
        return self._model()


class HookCloudSettingsSource(SettingsSource[ModelHookCloudCaptureOverlay]):
    """The hook_cloud_capture settings: store, last read, bootstrap file, then route off."""

    def __init__(
        self, store_document: DocumentReader, bootstrap_document: DocumentReader
    ) -> None:
        super().__init__(
            store_document,
            bootstrap_document,
            ModelHookCloudCaptureOverlay,
            HOOK_CLOUD_CAPTURE_OVERLAY_ID,
        )


def bootstrap_file_document(
    environ: Mapping[str, str] | None = None,
    overlay_id: str = HOOK_CLOUD_CAPTURE_OVERLAY_ID,
) -> Mapping[str, Any] | None:
    path = find_node_overlay(overlay_id, environ)
    if path is None:
        return None
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def snapshot_store(
    open_bus: Callable[[], Any],
    contract: Mapping[str, Any],
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> BusSnapshotOverlayStore:
    """The snapshot reader as ``onex settings get`` builds it: read to the end of the topic, not for a fixed window.

    A fresh consumer group replays the whole topic in order and an overlay's newest record comes last. A fixed
    ``read_window_s`` (30 s) ended part way: measured 2026-12-21, it delivered 8,007 of 11,814 records and found no
    ``hook_cloud_capture`` record, so the sender fell back to its bootstrap file and ran ``batch_size`` 50 while the
    store held 25 (revision 12). The idle stop, the maximum window and the tail age bound are the node contract's own."""
    config = contract["config"]
    return BusSnapshotOverlayStore(
        open_bus=open_bus,
        topic=contract["snapshot_read"]["topic"],
        group_prefix=config["group_prefix"],
        window_s=float(config["read_window_s"]),
        idle_stop_s=float(config["read_idle_stop_s"]),
        max_window_s=float(config["read_max_window_s"]),
        tail_max_age_s=float(config["read_tail_max_age_s"]),
        clock=clock,
    )


def snapshot_document(
    store: BusSnapshotOverlayStore, overlay_id: str
) -> Mapping[str, Any] | None:
    """The newest record's document of the overlay, or None when the snapshot holds no record of it."""
    record = asyncio.run(store.read_current(overlay_id))
    if record is None:
        return None
    document = record.get("document")
    return document if isinstance(document, dict) else None


def live_store_document(
    overlay_id: str = HOOK_CLOUD_CAPTURE_OVERLAY_ID,
) -> Mapping[str, Any] | None:
    """The store's current document, read the way ``onex settings get`` reads it (the snapshot topic, to its end)."""
    from omnimarket.handlers.node_overlay_reader import load_structured_overlay
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        LOADER_NODE,
        _contract,
    )

    contract = _contract()
    # The loader's overlay is the bootstrap pointer to the store's bus: read from the file only.
    overlay = load_structured_overlay(
        LOADER_NODE, ModelOverlayStoreLoadOverlay, os.environ, store=None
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

    return snapshot_document(snapshot_store(open_bus, contract), overlay_id)


__all__ = [
    "HookCloudSettingsSource",
    "SettingsSource",
    "bootstrap_file_document",
    "live_store_document",
    "snapshot_document",
    "snapshot_store",
]
