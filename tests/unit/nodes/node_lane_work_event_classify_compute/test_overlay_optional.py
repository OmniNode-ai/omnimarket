# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane work classifier and orchestrator overlay documents are bootstrap fallbacks, so the overlay load check does not require them.

Both nodes read the bound overlay when one is bound and otherwise the overlay.example.yaml beside the node
(the classifier's bootstrap file, the orchestrator's bootstrap values), so no deployed overlay document need
exist before the code merges. A contract that left the overlay required fails the added-nodes check on every
hosted runner until a document is deployed first.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

pytestmark = pytest.mark.unit

NODES_DIR = Path(__file__).resolve().parents[4] / "src" / "omnimarket" / "nodes"


@pytest.mark.parametrize(
    "node",
    ["node_lane_work_event_classify_compute", "node_lane_work_orchestrator"],
)
def test_the_overlay_is_declared_optional(node: str) -> None:
    requirement = overlay_requirement(NODES_DIR / node)
    assert requirement is not None
    assert requirement.required is False
    assert requirement.overlay_id == node


@pytest.mark.parametrize(
    "node",
    ["node_lane_work_event_classify_compute", "node_lane_work_orchestrator"],
)
def test_the_bootstrap_example_is_still_shipped(node: str) -> None:
    assert (NODES_DIR / node / "overlay.example.yaml").is_file()
