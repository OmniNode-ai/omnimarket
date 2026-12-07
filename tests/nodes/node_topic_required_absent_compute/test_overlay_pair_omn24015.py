# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay the node requires loads through the node's own rule model (OMN-24015).

The deployment document at node_topic_required_absent_compute/overlay.yaml pins
this model; the example shipped beside the node must load through the same model, and a stray or missing key must refuse.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.model_topic_required_absent import ModelRequiredAbsentRule

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_topic_required_absent_compute"
)


def test_example_overlay_loads_through_the_rule_model() -> None:
    rule = ModelRequiredAbsentRule.model_validate(
        yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())
    )
    assert rule.min_live_topics == 10


def test_control_a_stray_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelRequiredAbsentRule.model_validate({"min_live_topics": 10, "extra": 1})


def test_control_a_missing_minimum_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelRequiredAbsentRule.model_validate({})
