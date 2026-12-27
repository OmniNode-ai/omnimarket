# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Advisory red alarm: reds on checks that are not required, grouped by cause (OMN-28193)."""

from omnimarket.nodes.node_advisory_red_alarm_compute.handlers.handler_advisory_red_alarm import (
    HandlerAdvisoryRedAlarm,
)


class NodeAdvisoryRedAlarmCompute(HandlerAdvisoryRedAlarm):
    """ONEX entrypoint for the advisory red alarm."""


__all__ = ["HandlerAdvisoryRedAlarm", "NodeAdvisoryRedAlarmCompute"]
