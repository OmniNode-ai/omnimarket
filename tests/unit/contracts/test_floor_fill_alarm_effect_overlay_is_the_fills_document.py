# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor fill alarm effect reads the ``floor_fill_alarm`` section of the floor fill's own overlay document (OMN-24873).

The fill's entry carries that section beside ``floor_fill`` and ``floor_fill_live`` and runs the check after each live tick, so
the alarm effect has no overlay document of its own: its requirement resolves to the fill's document, which is already published.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"


def test_alarm_effect_overlay_requirement_is_the_fills_document() -> None:
    requirement = overlay_requirement(NODES / "node_floor_fill_alarm_effect")
    assert requirement is not None
    assert requirement.overlay_id == "node_floor_fill_orchestrator"
    assert requirement.source == "contract_block"
    assert requirement.required is True
