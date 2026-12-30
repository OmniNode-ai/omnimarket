# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every cause key in the recorded alarm rows gets one dispatch or one skip reason (OMN-24200)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_alarm_owner_responder_compute import (
    HandlerAlarmOwnerResponder,
    ModelAlarmOwnerPolicy,
    ModelAlarmOwnerRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = (
    ROOT
    / "tests/nodes/node_alarm_owner_responder_compute/fixtures/lab_alarm_friction_rows_2026-11-03.txt"
)
OVERLAY = (
    ROOT
    / "src/omnimarket/nodes/node_alarm_owner_responder_compute/alarm_owner.overlay.example.yaml"
)

CANARY = "delegation-chain-canary:OmniNode-ai/omnibase_infra chain-canary.yml@dev"
HEARTBEAT = "dev-tag-heartbeat:omnimarket"
OUTSIDE = {
    "broker-listener:broker-listener:host:19092": 1,
    "consumer-group-lag:local.omnimarket-projections.delegation-writer.consume.v1": 1,
    "consumer-group-lag:local.omnimarket-projections.savings-writer.consume.v1": 1,
    "container-unhealthy:lane-census-drift:lab-host:41fe61cf4e2f1a8b": 1,
    "container-unhealthy:lane-census-drift:lab-host:30c6c2f055244af2": 1,
    "lab-pass-receipt:68fc18b09f39697b11a4353b189ceb6651587ef2": 1,
    "lab-pass-receipt:500a9d04a79bbffb36c764744c66121604fb7a0c": 1,
}


def _request(now: str, *, repeat_first: bool = False) -> ModelAlarmOwnerRequest:
    rows = tuple(FIXTURE.read_text("utf-8").splitlines())
    if repeat_first:
        # A second raise of the first (outside-policy) key, at a later stamp.
        rows = (*rows, rows[0].replace("2026-11-02T18:32:49", "2026-11-02T19:00:00"))
    policy = yaml.safe_load(OVERLAY.read_text("utf-8"))["alarm_owner_policy"]
    return ModelAlarmOwnerRequest(
        rows=rows, now=now, policy=ModelAlarmOwnerPolicy.model_validate(policy)
    )


def test_one_dispatch_per_owned_key_and_a_skip_reason_for_every_other_key() -> None:
    result = HandlerAlarmOwnerResponder().handle(_request("2026-11-13T12:00:00Z"))

    assert Counter(d.cause_key for d in result.dispatches) == {
        CANARY: 1,
        HEARTBEAT: 1,
    }
    assert {s.cause_key: s.reason for s in result.skipped} == dict.fromkeys(
        OUTSIDE, "condition-outside-policy"
    )
    assert len(result.skipped) == len(OUTSIDE)


def test_an_outside_policy_key_raised_twice_is_skipped_once() -> None:
    result = HandlerAlarmOwnerResponder().handle(
        _request("2026-11-13T12:00:00Z", repeat_first=True)
    )

    key = "broker-listener:broker-listener:host:19092"
    assert [s.occurrences for s in result.skipped if s.cause_key == key] == [2]
    assert result.outside_conditions == len(OUTSIDE) + 1


def test_below_bound_and_outside_policy_keys_each_carry_their_own_reason() -> None:
    result = HandlerAlarmOwnerResponder().handle(_request("2026-11-03T13:00:00Z"))

    reasons = {s.cause_key: s.reason for s in result.skipped}
    assert reasons[CANARY] == "below-bound"
    assert {reasons[key] for key in OUTSIDE} == {"condition-outside-policy"}
    assert [d.cause_key for d in result.dispatches] == [HEARTBEAT]
