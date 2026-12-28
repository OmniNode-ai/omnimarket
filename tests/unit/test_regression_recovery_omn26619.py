# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scan that finds every watched delegation check green again says so once (OMN-26619 AC13)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
)
from tests.unit.regression_support import T0, TOPICS, Rig, runs

pytestmark = pytest.mark.unit


def _clears(rig: Rig) -> list[ModelLabAlarmDeliveryRequest]:
    return [
        sent
        for sent in rig.publisher.on(TOPICS["alarm_delivery_requested"])
        if isinstance(sent, ModelLabAlarmDeliveryRequest)
        and sent.condition == rig.settings.regression_condition
        and sent.outcome is EnumDeliveryCondition.OK
    ]


def _scan(rig: Rig, hours: float) -> None:
    rig.handler.handle(ModelRegressionScanRequest(now=T0 + timedelta(hours=hours)))


def test_all_checks_green_again_sends_a_recovery_notice() -> None:
    rig = Rig({"C14": runs("ggrg"), "C13": runs("gggg")})
    _scan(rig, hours=3.1)
    assert _clears(rig) == []
    _scan(rig, hours=3.2)
    assert [c.recovery_detail for c in _clears(rig)] == [
        "every watched delegation check reads green again"
    ]


def test_one_check_still_red_sends_no_recovery_notice() -> None:
    rig = Rig({"C14": runs("gggr"), "C13": runs("gggg")})
    _scan(rig, hours=3.1)
    _scan(rig, hours=3.2)
    assert _clears(rig) == []
