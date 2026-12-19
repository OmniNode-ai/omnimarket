# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An open item of a read-only host raises nothing; the same item of a required host still alarms (OMN-27878).

A host the deployment overlay declares read-only runs no drift job, so its frozen fleet-fold row can
never clear. The decision skips its open items; the control row on a required host keeps the alarm.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_running_vs_merged_alarm import (
    HandlerRunningVsMergedAlarm,
    request_from_fleet,
)

NOW = datetime.fromisoformat("2026-12-19T03:00:00+00:00")


def _fleet(host: str) -> dict[str, object]:
    return {
        "folded_at": "2026-12-19T03:00:00Z",
        "hosts": [
            {
                "host": host,
                "open": [
                    {
                        "key": "plugin:omni@omninode-internal",
                        "kind": "plugin",
                        "observed": "installed 0.4.542 merged 0.4.543",
                        "first_seen_at": "2026-12-09T15:00:00Z",
                    }
                ],
            }
        ],
    }


def test_read_only_host_open_item_no_alarm() -> None:
    request = request_from_fleet(_fleet("host-a"), NOW, read_only_hosts=("host-a",))
    result = HandlerRunningVsMergedAlarm().handle(request)
    assert result.state == "OK"
    assert result.findings == ()


def test_required_host_same_item_still_alarms() -> None:
    request = request_from_fleet(_fleet("host-b"), NOW, read_only_hosts=("host-a",))
    result = HandlerRunningVsMergedAlarm().handle(request)
    assert result.state != "OK"
    (finding,) = result.findings
    assert finding.level == "missing"
    assert finding.loop.startswith("running-vs-merged:")
