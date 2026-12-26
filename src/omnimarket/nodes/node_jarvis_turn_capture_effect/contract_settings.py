# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings this node's contract declares, read where the handler is built."""

from __future__ import annotations

from importlib import resources

import yaml

from omnimarket.nodes.node_jarvis_turn_capture_effect.models import (
    ModelJarvisTurnCaptureSettings,
)


def contract_settings() -> ModelJarvisTurnCaptureSettings:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_jarvis_turn_capture_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelJarvisTurnCaptureSettings(
        topic=contract["event_bus"]["publish_topics"][0], **contract["config"]
    )


__all__: list[str] = ["contract_settings"]
