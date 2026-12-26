# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Behaviour the plugin's older node copies had and these nodes must keep (OMN-21414)."""

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_lane_queue_argv_compute import NodeLaneQueueArgvCompute
from omnimarket.nodes.node_lane_queue_argv_compute.models.model_lane_queue_argv import (
    ModelLaneQueueArgvRequest,
)
from omnimarket.nodes.node_link_gate_compute import node as link_node

pytestmark = pytest.mark.unit


def test_a_queue_relaunch_keeps_the_escalation_reason() -> None:
    given = {"lane": "lane-a", "model": "opus", "escalation_reason": "why it needs it"}
    argv = (
        NodeLaneQueueArgvCompute()
        .handle(ModelLaneQueueArgvRequest(given, "pinned.md"))
        .argv
    )
    assert argv[argv.index("--escalation-reason") + 1] == "why it needs it"


def test_the_caller_supplies_the_loss_bar_that_benches_a_host() -> None:
    judge = link_node.NodeLinkGateCompute().handle
    request = link_node.ModelLinkGateRequest
    raised = judge(request(loss_pct=40.0, prior=(40.0,), max_loss_pct=50.0))
    assert raised.refusal is None
    assert raised.degraded
    lowered = judge(request(loss_pct=15.0, prior=(15.0,), max_loss_pct=10.0))
    assert lowered.refusal is not None
    assert "over 10%" in lowered.refusal
    assert judge(request(loss_pct=40.0, prior=(40.0,))).refusal is not None


def test_a_loss_bar_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValidationError, match="greater than 0"):
        link_node.ModelLinkGateRequest(loss_pct=1.0, max_loss_pct=0.0)
