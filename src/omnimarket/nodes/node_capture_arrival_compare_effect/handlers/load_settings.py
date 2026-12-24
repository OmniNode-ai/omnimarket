# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The limit and the expected hosts, read from the settings store (OMN-28246).

No value is carried by the contract or the code: a store with no record of this node gives unset settings, and the run fails naming them.
"""

from __future__ import annotations

from importlib import resources
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelCaptureArrivalSettings,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

NODE_NAME = "node_capture_arrival_compare_effect"


def alarm_command_topic() -> str:
    """The lab alarm delivery command topic, as this node's contract declares it."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["alarm_command_topic"])


def load_settings() -> ModelCaptureArrivalSettings:
    """The store's values; no record (or a stale one) leaves them unset and the run fails naming them."""
    try:
        document: dict[str, Any] = dict(read_overlay(NODE_NAME).document)
    except NodeOverlayError:
        document = {}
    return ModelCaptureArrivalSettings.model_validate(document)


__all__ = ["NODE_NAME", "alarm_command_topic", "load_settings"]
