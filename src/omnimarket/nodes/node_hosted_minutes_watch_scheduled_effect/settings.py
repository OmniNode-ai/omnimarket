# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings of the scheduled watch, read through the settings store with the contract's own defaults.

Overlay id ``node_hosted_minutes_watch_scheduled_effect`` (set with ``node_overlay_setting_set_effect``). The node ships
no overlay file: the contract's ``settings.defaults`` block is what it starts from, and a stored key replaces its
default. The limit and the alert fraction are the cloud owner's fixed values, not settings.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import resources
from typing import Any

import yaml

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_overlay_store_read_effect.handlers.handler_overlay_store_read import (
    OverlayStaleError,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

from .models import ModelHostedMinutesScheduledSettings

NODE_NAME = "node_hosted_minutes_watch_scheduled_effect"
INCLUDED_MINUTES = 50000
ALERT_FRACTION = 0.8

ProtocolStoreDocumentReader = Callable[[str], Mapping[str, Any] | None]


def contract_defaults() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["settings"]["defaults"])


def read_store_document(overlay_id: str) -> Mapping[str, Any] | None:
    """The store's document, or None when this host's store serves none; a stale record refuses."""
    try:
        return dict(read_overlay(overlay_id).document)
    except OverlayStaleError:
        raise
    except NodeOverlayError:
        return None


def load_settings(
    reader: ProtocolStoreDocumentReader = read_store_document,
) -> ModelHostedMinutesScheduledSettings:
    merged = {**contract_defaults(), **(reader(NODE_NAME) or {})}
    return ModelHostedMinutesScheduledSettings.model_validate(merged)
