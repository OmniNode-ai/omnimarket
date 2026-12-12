# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay document the paired overlay repository supplies loads through the node's own model, or is refused."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
    ModelCommandDoorOverlay,
)

EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_gateway_command_door_effect/overlay.example.yaml"
)


def test_example_overlay_loads_through_the_node_model() -> None:
    overlay = ModelCommandDoorOverlay.model_validate(
        yaml.safe_load(EXAMPLE.read_text())
    )
    assert len(overlay.tenants) == 1
    assert overlay.limits.allowed_kinds == ("delegation-request",)


def test_claims_only_overlay_is_refused() -> None:
    with pytest.raises(ValidationError, match="Field required"):
        ModelCommandDoorOverlay.model_validate({"claims": {}})
