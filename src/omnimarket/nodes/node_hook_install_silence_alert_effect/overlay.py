# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The installs we own and the windows, read at evaluation time from the settings store (OMN-26658).

Each setting is read through the settings store's reader (node_overlay_store_read_effect), laid over the defaults this
node's contract carries under ``overlay.defaults``. No settings file is read or shipped: a store with no record of this
node starts the node from the contract's defaults, and a value is set with node_overlay_setting_set_effect.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_hook_install_silence_alert_effect.models import (
    ModelHookInstallSilenceOverlay,
    ModelHookInstallSilenceSettings,
)
from omnimarket.nodes.node_overlay_store_read_effect.handlers.handler_overlay_store_read import (
    OverlayStaleError,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

NODE_NAME = "node_hook_install_silence_alert_effect"

ProtocolStoreDocumentReader = Callable[[str], dict[str, Any] | None]


def contract_defaults() -> dict[str, Any]:
    """The values the node needs to start, as its contract declares them."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["overlay"]["defaults"])


def read_store_document(overlay_id: str) -> dict[str, Any] | None:
    """The store reader's document for ``overlay_id``, or None when the store keeps no record of it on this host."""
    try:
        return dict(read_overlay(overlay_id).document)
    except OverlayStaleError:
        raise
    except NodeOverlayError:
        return None


def load_settings(
    reader: ProtocolStoreDocumentReader | None = None,
) -> ModelHookInstallSilenceSettings:
    """The contract's defaults with the store's keys laid over them; a stored value that fails its model refuses."""
    document = (reader or read_store_document)(NODE_NAME) or {}
    try:
        stored = ModelHookInstallSilenceOverlay.model_validate(document)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise ValueError(
            f"{NODE_NAME}: the settings store's document is invalid at: {fields}"
        ) from None
    merged = contract_defaults() | stored.model_dump(exclude_none=True)
    return ModelHookInstallSilenceSettings.model_validate(merged)


__all__ = ["NODE_NAME", "contract_defaults", "load_settings", "read_store_document"]
