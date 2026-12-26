# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The limit and the expected hosts, read from the settings store (OMN-28246).

No value is carried by the contract or the code: a store with no record of this node raises, and the handler fails the run naming the unset settings.
"""

from __future__ import annotations

from datetime import timedelta
from importlib import resources
from typing import Any

import yaml

from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelCaptureArrivalSettings,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

NODE_NAME = "node_capture_arrival_compare_effect"


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    document: dict[str, Any] = yaml.safe_load(text)
    return document


def alarm_command_topic() -> str:
    """The lab alarm delivery command topic, as this node's contract declares it."""
    return str(_contract()["alarm_command_topic"])


def window_length() -> timedelta:
    """The length of the compared window, as this node's contract declares it."""
    return timedelta(hours=int(_contract()["window_hours"]))


def load_settings() -> ModelCaptureArrivalSettings:
    """The store's values; no record (or a stale one) raises and the handler fails the run naming both settings."""
    document: dict[str, Any] = dict(read_overlay(NODE_NAME).document)
    return ModelCaptureArrivalSettings.model_validate(document)


__all__ = ["NODE_NAME", "alarm_command_topic", "load_settings", "window_length"]
