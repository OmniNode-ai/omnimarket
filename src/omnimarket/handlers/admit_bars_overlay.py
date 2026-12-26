# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the shared lab admission limits from the settings store, their only home (OMN-28225).

The values are the store's record of overlay id ``node_host_capability_compute``. A process that declares a settings
store reads that store; one that declares none reads the store's snapshot topic, the way ``onex settings get`` does. A
store that is not declared or cannot be read, holds no record, or lacks or holds an invalid value for a key raises
``AdmitLimitsUnreadError`` naming the keys. Nothing falls back to a number.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from pydantic import ValidationError

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    document_from_store,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_admit_bars import ModelAdmitBars, ModelAdmitBarsOverlay

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_READ_WORKERS = int(
    packaged_contract_value("omnimarket.handlers", "admit_bars_overlay", "read_workers")
)

OVERLAY_ID = "node_host_capability_compute"
#: The settings a store must hold; an optional one is named only when its stored value is invalid.
ADMIT_KEYS: tuple[str, ...] = tuple(
    f"admit.{name}"
    for name, field in ModelAdmitBars.model_fields.items()
    if field.is_required()
)
_ALL_KEYS: tuple[str, ...] = tuple(
    f"admit.{name}" for name in ModelAdmitBars.model_fields
)


class AdmitLimitsUnreadError(NodeOverlayError):
    """The limits could not be read; ``keys`` names each setting that is unread."""

    def __init__(self, reason: str, keys: tuple[str, ...] = ADMIT_KEYS) -> None:
        self.keys = keys
        super().__init__(
            f"{OVERLAY_ID}: {reason}; unread setting(s): {', '.join(keys)}",
            overlay_id=OVERLAY_ID,
        )


def _snapshot_document() -> object | None:
    """The store's current document read from its snapshot topic, from sync code in or out of a running loop.

    The bus it is read over is the one this process's own inputs declare.
    """
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
        live_store_document,
    )

    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
        return pool.submit(live_store_document, OVERLAY_ID).result()


def load_admit_bars(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelAdmitBars:
    """The limits in force."""
    env = os.environ if environ is None else environ
    try:
        chosen = resolve_declared_overlay_store(env) if store is None else store
        document = (
            _snapshot_document()
            if chosen is None
            else document_from_store(chosen, OVERLAY_ID)
        )
    except Exception as exc:  # any failure is one fact: the store could not be read
        raise AdmitLimitsUnreadError(
            f"the settings store could not be read ({type(exc).__name__})"
        ) from None
    if document is None:
        raise AdmitLimitsUnreadError("the settings store holds no record of it")
    try:
        return ModelAdmitBarsOverlay.model_validate(document).admit
    except ValidationError as exc:
        unread: set[str] = set()
        for error in exc.errors(include_input=False, include_context=False):
            path = ".".join(str(part) for part in error["loc"])
            # An error on a key names that key; one on a parent names the required keys under it.
            unread.update(key for key in _ALL_KEYS if key == path)
            unread.update(key for key in ADMIT_KEYS if key.startswith(f"{path}."))
        raise AdmitLimitsUnreadError(
            "the stored record lacks a value or holds an invalid one",
            tuple(key for key in _ALL_KEYS if key in unread) or ADMIT_KEYS,
        ) from None


__all__ = [
    "ADMIT_KEYS",
    "OVERLAY_ID",
    "AdmitLimitsUnreadError",
    "load_admit_bars",
]
