# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fill pass alarm that ends carries a recovery notice the delivery posts once (OMN-26619 AC13)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.lab_alarm_delivery import EnumDeliveryCondition
from tests.nodes.node_lane_fill_tick_effect.test_host_takes_no_lane_omn28116 import (
    T0,
    _claim,
    _Lab,
)

pytestmark = pytest.mark.unit


def test_a_host_that_takes_a_lane_again_sends_a_recovery_notice(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.queue_line()
    for minute in (0, 10, 20, 30):
        lab.run(minute)
    assert [r.outcome for r in lab.sent] == [EnumDeliveryCondition.ALARM]
    assert lab.sent[0].recovery_detail == ""

    lab.claims.append(_claim("q-new", "host-a", T0.replace(minute=35)))
    lab.run(40)

    assert lab.sent[-1].outcome is EnumDeliveryCondition.OK
    assert lab.sent[-1].recovery_detail.startswith("lane_host_takes_no_lane_host-a: ")
    assert "takes lanes again" in lab.sent[-1].recovery_detail
