# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded overlay refusal of omnimarket#7030 is classified overlay_pr_needed and folds from `red` to help (OMN-26698).

The fixture is the failing step of the overlay-main-load job as CI recorded it. The classifier reads it with the
bootstrap overlay; the reducer folds the event it returns from the `red` state.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_core.enums.enum_lane_work_event import EnumLaneWorkEvent
from omnibase_core.enums.enum_lane_work_state import EnumLaneWorkState
from omnibase_core.models.lane_work import ModelLaneWorkChange, ModelLaneWorkState

from omnimarket.nodes.node_lane_work_event_classify_compute.handlers.handler_lane_work_event_classify import (
    HandlerLaneWorkEventClassify,
)
from omnimarket.nodes.node_lane_work_event_classify_compute.models.model_lane_work_classify_overlay import (
    ModelLaneWorkClassifyOverlay,
)

from .conftest_lane_work import Driver

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = ROOT / "tests" / "fixtures" / "lane_work_spike3" / "2026-11-27"
OVERLAY = (
    ROOT
    / "src/omnimarket/nodes/node_lane_work_event_classify_compute/overlay.example.yaml"
)
REFUSAL = "omnimarket_7030_overlay_main_load_job_140823465576.txt"
HEAD = "0dbe3156e52dcb33b15fc3c82f5959de6691a4de"


def _red_state() -> ModelLaneWorkState:
    return ModelLaneWorkState(
        workflow_id="replay-1",
        change=ModelLaneWorkChange(
            owner="OmniNode-ai", repo="omnimarket", pr_number=1, ticket="OMN-26043"
        ),
        state=EnumLaneWorkState.RED,
        seq=4,
        expected_head=HEAD,
        worker_lane="red-1",
    )


def _classify(fixture: str) -> object:
    overlay = ModelLaneWorkClassifyOverlay.model_validate(
        yaml.safe_load(OVERLAY.read_text())
    )
    return HandlerLaneWorkEventClassify(load_overlay=lambda: overlay).classify(
        raw_result=(FIXTURES / fixture).read_text(), state=_red_state()
    )


def test_7030_overlay_refusal_is_overlay_pr_needed_and_routes_to_help() -> None:
    event = _classify(REFUSAL)
    assert event is not None
    assert event.kind is EnumLaneWorkEvent.OVERLAY_PR_NEEDED
    driver = Driver("red")
    result = driver.handler.reduce(
        driver.state, event, "2026-11-28T02:00:00Z", driver.config
    )
    assert result.outcome == "transition", result.refusal
    assert result.state.name == "help_requested"
    assert result.intents[0].name == "help_request"


def test_a_log_without_the_overlay_refusal_is_not_overlay_pr_needed() -> None:
    event = _classify("omnimarket_6573_canonical_file_shape_job_139519889541.txt")
    assert event is None or event.kind is not EnumLaneWorkEvent.OVERLAY_PR_NEEDED
