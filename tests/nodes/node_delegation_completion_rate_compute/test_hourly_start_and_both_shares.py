# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23108 AC4: nothing subscribes to an unpublished command topic; an hourly unit starts the reading; the row shows both shares."""

from __future__ import annotations

from importlib.resources import files
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_delegation_completion_rate_effect import (
    runtime_delegation_rate,
)
from omnimarket.projection.envelope import DATA_SOURCE_EXPERIMENT
from tests.nodes.node_delegation_completion_rate_compute.completion_rate_support import (
    above_bound_hour,
    contract,
    event,
)
from tests.nodes.node_delegation_completion_rate_effect.test_day_unfinished_without_reason import (
    run,
)

pytestmark = pytest.mark.unit

UNIT = "delegation-completion-rate-hourly-systemd"


def test_both_shares_are_on_the_row() -> None:
    rows = (
        *above_bound_hour(),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT),
        event(120, ok=True, source=DATA_SOURCE_EXPERIMENT),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT, shadow=True),
    )
    result = run(rows)
    assert result.unfinished_share == 0.0
    assert " unfinished_share=0.0000 " in result.row
    assert " unfinished_share_with_synthetic=0.0072 " in result.row


def test_no_command_subscription_and_no_owed_caller() -> None:
    declared = contract()
    assert declared["event_bus"]["subscribe_topics"] == []
    assert "input_subscriptions" not in declared
    assert "caller_owed" not in declared


def _unit() -> dict[str, Any]:
    text = (
        files("omnimarket.nodes.node_host_installer_registry_units")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)["units"][UNIT]
    return loaded


def test_the_hourly_unit_runs_the_effect_node() -> None:
    unit = _unit()
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["module"] == "omnimarket.nodes.node_delegation_completion_rate_effect"


def test_the_unit_command_line_reads_and_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []

    def fake(write: bool) -> int:
        seen.append(write)
        return 0

    monkeypatch.setattr(runtime_delegation_rate, "_run", fake)
    argv = ["--omni-home", "h", "--state-dir", "s"]
    assert runtime_delegation_rate.main(argv) == 0
    assert seen == [True]
