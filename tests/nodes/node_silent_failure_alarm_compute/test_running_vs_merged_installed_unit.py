# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An installed host unit whose pinned tree is behind the clone is a running-vs-merged surface (OMN-23497).

onex-secret-reading-hourly ran a month-old pinned tree under installed-units/<unit>/omnimarket while its
fixes sat merged on dev; the alarm had no surface kind for an installed unit, so nothing named it.
The fold item kind ``installed-unit`` carries one unit whose install-record commit differs from the host
clone's declared ref in the unit's node paths.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_running_vs_merged_alarm import (
    HandlerRunningVsMergedAlarm,
    request_from_fleet,
)

NOW = datetime.fromisoformat("2026-12-14T08:00:00+00:00")
OBSERVED = (
    "unit-behind: install-record 306ebb98b6 differs from clone a974c83a6c in node paths"
)


def _result(first_seen: str, kind: str = "installed-unit"):
    fleet = {
        "folded_at": "2026-12-14T08:00:00Z",
        "hosts": [
            {
                "host": "alpha",
                "open": [
                    {
                        "key": "installed-unit:secret-reading",
                        "kind": kind,
                        "observed": OBSERVED,
                        "first_seen_at": first_seen,
                        "verdict": "DRIFT",
                    }
                ],
            }
        ],
    }
    return HandlerRunningVsMergedAlarm().handle(request_from_fleet(fleet, NOW))


def test_a_unit_behind_for_over_an_hour_is_named_with_its_repair() -> None:
    result = _result("2026-12-14T06:00:00Z")
    assert result.state == "MISSING"
    finding = result.findings[0]
    assert finding.loop == "running-vs-merged:installed-unit:alpha:secret-reading"
    assert "306ebb98b6" in finding.why
    assert "node_host_installer_registry_units" in finding.fix
    assert "secret-reading" in finding.fix


def test_a_unit_behind_for_under_an_hour_is_not_yet_a_finding() -> None:
    assert _result("2026-12-14T07:30:00Z").state == "OK"


def test_control_an_unknown_kind_is_still_ignored() -> None:
    assert _result("2026-12-14T06:00:00Z", kind="something-else").state == "OK"
