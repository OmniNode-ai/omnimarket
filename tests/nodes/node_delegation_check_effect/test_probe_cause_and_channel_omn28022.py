# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two seams of the delegation check tenant alarm of node_lab_alarm (OMN-28022).

The failing step an alarm names is the one the HTTP pickup source read from the served row, and the probe form of the
CLI verb posts nothing to the alarm channel.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    HandlerDelegationCheckTenantFailing,
    load_rules,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    HttpDelegationPickupSource,
    load_pickup_exposure,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    run_delegation_check_tenant_failing,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_NOW = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)
_TENANT = "example-check-tenant"
_STEP = "delegation-terminal-refused"


def _handler(channel: InMemoryAlarmChannel) -> HandlerDelegationCheckTenantFailing:
    """The handler over the real HTTP source, serving two failed runs, and an in-memory delivery."""
    rows = [
        {
            "queue_wait_ms": 1500,
            "written_at": f"2026-12-27T06:{minute}:00+00:00",
            "terminal_ok": False,
            "terminal_failure_cause": _STEP,
            "data_source": "real",
        }
        for minute in ("30", "45")
    ]
    source = HttpDelegationPickupSource(
        url_reader=lambda: "http://example-host",
        exposure=load_pickup_exposure(),
        tenant=_TENANT,
        timeout_seconds=1,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"rows": rows, "truncated": False})
        ),
    )
    delivery_overlay = yaml.safe_load(
        (_SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    return HandlerDelegationCheckTenantFailing(
        rules=load_rules(),
        sources={_TENANT: source},
        delivery=HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(delivery_overlay),
            channel=channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: _NOW,
        ),
        clock=lambda: _NOW,
    )


def test_the_alarm_names_the_failing_step_the_pickup_source_read() -> None:
    channel = InMemoryAlarmChannel()

    run_delegation_check_tenant_failing(
        "delegation-check-tenant-failing", handler=_handler(channel)
    )

    assert len(channel.posts) == 1
    assert f"failing step: {_STEP}" in channel.posts[0][1]


def test_the_probe_verb_posts_nothing_to_the_alarm_channel(
    capsys: pytest.CaptureFixture[str],
) -> None:
    channel = InMemoryAlarmChannel()

    run_delegation_check_tenant_failing(
        "delegation-check-tenant-failing-probe", handler=_handler(channel)
    )

    assert "DELEGATION-CHECK-TENANT-FAILING outcome=ALARM" in capsys.readouterr().out
    assert channel.posts == []
