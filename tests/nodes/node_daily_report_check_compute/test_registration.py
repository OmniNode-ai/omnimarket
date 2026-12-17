# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The registered route resolves to the plain typed handler and its request model."""

from importlib import import_module

import pytest

from omnimarket.adapters.codex.local_runtime_dispatch import _resolve_node_route
from omnimarket.nodes.node_daily_report_check_compute.handlers.handler_daily_report_check import (
    HandlerDailyReportCheck,
)
from omnimarket.nodes.node_daily_report_check_compute.models import (
    ModelDailyReportCheckRequest,
)

pytestmark = pytest.mark.unit


def test_registered_route() -> None:
    route = _resolve_node_route("node_daily_report_check_compute")
    assert route.command_topic == "onex.cmd.omnimarket.daily-report-check-requested.v1"
    assert route.terminal_topic == "onex.evt.omnimarket.daily-report-checked.v1"
    assert (
        getattr(import_module(route.handler_module), route.handler_class)
        is HandlerDailyReportCheck
    )
    assert (
        getattr(import_module(route.input_model_module), route.input_model_name)
        is ModelDailyReportCheckRequest
    )
