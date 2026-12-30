# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the lab rollout decision compute handler."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_rollout_decision_compute.handlers.handler_lab_rollout_decision import (
    HandlerLabRolloutDecision,
)
from omnimarket.nodes.node_lab_rollout_decision_compute.models import (
    EnumRolloutAlarmKind,
    ModelLabRolloutDecisionRequest,
    ModelWorkloadImage,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_rollout_decision_compute/contract.yaml"
)

NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
NAMESPACE = "lab-ns"


def test_newest_tag_picked_by_build_time_not_sha_string_order() -> None:
    """Tag with later build time wins even if its sha8 is lexicographically smaller."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(
            "20260615T1000Z-aaaa1111",
            "20260615T1100Z-bbbb2222",
        ),
        workload_images=(),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1100Z-bbbb2222"


def test_tie_break_by_larger_sha8_string() -> None:
    """Equal build times break by the larger sha8 string."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(
            "20260615T1000Z-aaaa1111",
            "20260615T1000Z-bbbb2222",
        ),
        workload_images=(),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1000Z-bbbb2222"


def test_garbage_tag_is_ignored_when_picking_newest() -> None:
    """Tags not matching YYYYMMDDTHHMMZ-sha8 are ignored."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(
            "not-a-tag",
            "20260615T1000Z-aaaa1111",
            "latest",
        ),
        workload_images=(),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1000Z-aaaa1111"


def test_roll_from_oldest_running_tag() -> None:
    """Roll from_tag is the running tag with the oldest build time among differing ones."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(
            "20260615T1000Z-aaaa1111",
            "20260615T1200Z-cccc3333",
        ),
        workload_images=(
            ModelWorkloadImage(image="svc-a", tag="20260615T0800Z-00000000"),
            ModelWorkloadImage(image="svc-b", tag="20260615T0900Z-11111111"),
        ),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1200Z-cccc3333"
    assert result.roll is not None
    assert result.roll.from_tag == "20260615T0800Z-00000000"
    assert result.roll.to_tag == "20260615T1200Z-cccc3333"
    assert result.roll.namespace == NAMESPACE


def test_no_roll_when_all_workloads_run_newest_tag() -> None:
    """No roll when every workload image already runs the newest tag."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=("20260615T1200Z-cccc3333",),
        workload_images=(
            ModelWorkloadImage(image="svc-a", tag="20260615T1200Z-cccc3333"),
        ),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1200Z-cccc3333"
    assert result.roll is None


def test_no_roll_when_no_workload_images() -> None:
    """No roll when there are no workload images."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=("20260615T1200Z-cccc3333",),
        workload_images=(),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    assert result.newest_tag == "20260615T1200Z-cccc3333"
    assert result.roll is None


def test_stale_alarm_at_24h_plus_1min() -> None:
    """A tag built 24 hours and 1 minute ago triggers a STALE_IMAGE alarm."""
    stale_time = NOW - timedelta(hours=24, minutes=1)
    stale_tag = stale_time.strftime("%Y%m%dT%H%MZ") + "-abcdef01"
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(stale_tag,),
        workload_images=(ModelWorkloadImage(image="svc-a", tag=stale_tag),),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    stale_alarms = [
        a for a in result.alarms if a.kind == EnumRolloutAlarmKind.STALE_IMAGE
    ]
    assert len(stale_alarms) == 1
    assert stale_alarms[0].image == "svc-a"
    assert stale_alarms[0].tag == stale_tag


def test_no_stale_alarm_at_exactly_24h() -> None:
    """A tag built exactly 24 hours ago does not trigger a STALE_IMAGE alarm."""
    exact_time = NOW - timedelta(hours=24)
    exact_tag = exact_time.strftime("%Y%m%dT%H%MZ") + "-abcdef01"
    request = ModelLabRolloutDecisionRequest(
        registry_tags=(exact_tag,),
        workload_images=(ModelWorkloadImage(image="svc-a", tag=exact_tag),),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    stale_alarms = [
        a for a in result.alarms if a.kind == EnumRolloutAlarmKind.STALE_IMAGE
    ]
    assert len(stale_alarms) == 0


def test_absent_from_registry_alarm() -> None:
    """A workload image whose tag is not in registry_tags gets TAG_ABSENT_FROM_REGISTRY."""
    request = ModelLabRolloutDecisionRequest(
        registry_tags=("20260615T1000Z-aaaa1111",),
        workload_images=(
            ModelWorkloadImage(image="svc-a", tag="20260615T0900Z-bbbb2222"),
        ),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    absent_alarms = [
        a
        for a in result.alarms
        if a.kind == EnumRolloutAlarmKind.TAG_ABSENT_FROM_REGISTRY
    ]
    assert len(absent_alarms) == 1
    assert absent_alarms[0].image == "svc-a"
    assert absent_alarms[0].tag == "20260615T0900Z-bbbb2222"


def test_both_alarms_on_one_image() -> None:
    """An image that is stale and absent from registry raises both alarms."""
    stale_time = NOW - timedelta(hours=48)
    stale_tag = stale_time.strftime("%Y%m%dT%H%MZ") + "-dead0000"
    request = ModelLabRolloutDecisionRequest(
        registry_tags=("20260615T1000Z-aaaa1111",),
        workload_images=(ModelWorkloadImage(image="svc-a", tag=stale_tag),),
        now=NOW,
        namespace=NAMESPACE,
    )
    result = HandlerLabRolloutDecision().handle(request)
    kinds = {a.kind for a in result.alarms}
    assert EnumRolloutAlarmKind.STALE_IMAGE in kinds
    assert EnumRolloutAlarmKind.TAG_ABSENT_FROM_REGISTRY in kinds
    assert len(result.alarms) == 2


def test_contract_declares_compute_node_type_and_handler_class() -> None:
    """contract.yaml declares node_type compute and handler class HandlerLabRolloutDecision."""
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert loaded["node_type"] == "compute"
    assert loaded["handler"]["class"] == "HandlerLabRolloutDecision"


def test_command_topic_routes_to_the_handler_and_result_event_is_published() -> None:
    """The subscribed command topic has a routing entry and the decided event is published."""
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    route = loaded["handler_routing"]["handlers"][0]
    assert route["topic"] == "onex.cmd.omnimarket.lab-rollout-decide.v1"
    assert route["message_category"] == "command"
    assert route["topic"] in loaded["event_bus"]["subscribe_topics"]
    assert (
        "onex.evt.omnimarket.lab-rollout-decided.v1"
        in loaded["event_bus"]["publish_topics"]
    )
    assert loaded["terminal_event"] == "onex.evt.omnimarket.lab-rollout-decided.v1"
