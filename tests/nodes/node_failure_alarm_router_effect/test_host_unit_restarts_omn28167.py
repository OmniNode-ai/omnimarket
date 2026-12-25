# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared host unit that restarts three times in an hour raises one BLOCKER (OMN-28167).

The journal lines are the ones a lab host recorded for a speech model unit that ran out of GPU memory on every start:
it cycled every 250 s, so it never reached the start limit and was never in ``systemctl --failed``.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_failure_alarm_router_effect.handler import (
    CommandPorts,
    HandlerFailureAlarmRouter,
)
from omnimarket.nodes.node_failure_alarm_router_effect.host_units import (
    declared_host_units,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelFailureAlarmRequest,
)
from tests.nodes.node_failure_alarm_router_effect.helpers import ORCHESTRATOR, base_rows

pytestmark = pytest.mark.unit

UNIT = "onex-media-stt.service"
SAMPLE = [
    json.dumps(
        {
            "UNIT": UNIT,
            "_SYSTEMD_UNIT": "init.scope",
            "PRIORITY": "6",
            "__REALTIME_TIMESTAMP": stamp,
            "MESSAGE": f"{UNIT}: Scheduled restart job, restart counter is at {count}.",
        }
    )
    for stamp, count in (
        ("1798106631583885", 1551),
        ("1798106882083995", 1552),
        ("1798107132586893", 1553),
        ("1798107383024896", 1554),
    )
]
NOW = datetime.fromtimestamp(1798107500, UTC)


def _document(path: Path) -> str:
    path.write_text(
        yaml.safe_dump(
            {
                "schema": "host_net_units.v1",
                "units": {
                    "media-stt": {
                        "kind": "systemd-system-service",
                        "platform": "linux",
                        "hosts": ["pool-a"],
                        "service": UNIT,
                        "files": [
                            {
                                "source": "stt.service",
                                "destination": f"/etc/systemd/system/{UNIT}",
                                "mode": "0644",
                            },
                            {
                                "source": "stt.slice",
                                "destination": "/etc/systemd/system/stt.slice",
                                "mode": "0644",
                            },
                        ],
                    }
                },
            }
        )
    )
    return str(path)


class _Ports(CommandPorts):
    """The real command ports with the host command answered from the sample and both sinks in memory."""

    def __init__(self, request: ModelFailureAlarmRequest, journal: str) -> None:
        super().__init__(request)
        self.journal = journal
        self.argvs: list[list[str]] = []
        self.rows: list[str] = base_rows()
        self.pushed: list[str] = []

    def _run(
        self, argv: list[str], *, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.argvs.append(argv)
        code = 255 if not self.journal else 0
        return subprocess.CompletedProcess(argv, code, self.journal, "no route")

    def read_rows(self) -> list[str]:
        return list(self.rows)

    def read_job_runs(self) -> list[str] | None:
        return None

    def append(self, request_id: str, rows: list[str]) -> None:
        self.rows.extend(rows)

    def push(self, text: str) -> None:
        self.pushed.append(text)


def _request(tmp_path: Path) -> ModelFailureAlarmRequest:
    return ModelFailureAlarmRequest(
        now=NOW,
        alert_command="true",
        host_units_files=(_document(tmp_path / "units.yaml"),),
    )


def test_declared_units_are_services_and_sockets(tmp_path: Path) -> None:
    assert declared_host_units((_document(tmp_path / "u.yaml"),)) == {"pool-a": (UNIT,)}


def test_recorded_restart_loop_raises_one_blocker(tmp_path: Path) -> None:
    request = _request(tmp_path)
    ports = _Ports(request, "\n".join(SAMPLE))
    router = HandlerFailureAlarmRouter(ports=ports)

    first = router.handle(request)
    second = router.handle(request)

    assert [alarm.subject for alarm in first.alarms] == [f"pool-a/{UNIT}"]
    assert "4 restarts in 60 minutes, NRestarts 1554" in first.alarms[0].kind
    assert second.alarms == ()
    assert len(ports.pushed) == 1
    assert any(f"{ORCHESTRATOR}: BLOCKER unit-restart-loop" in r for r in ports.rows)
    assert ports.argvs[0][-4:] == ["json", "--since=-120min", "-u", UNIT]
    assert "pool-a" in ports.argvs[0]


def test_two_restarts_do_not_alarm(tmp_path: Path) -> None:
    request = _request(tmp_path)
    ports = _Ports(request, "\n".join(SAMPLE[:2]))
    assert HandlerFailureAlarmRouter(ports=ports).handle(request).alarms == ()


def test_unread_host_is_a_named_gap(tmp_path: Path) -> None:
    request = _request(tmp_path)
    result = HandlerFailureAlarmRouter(ports=_Ports(request, "")).handle(request)
    assert result.alarms == ()
    assert any("host pool-a unreadable" in gap.reason for gap in result.gaps)
