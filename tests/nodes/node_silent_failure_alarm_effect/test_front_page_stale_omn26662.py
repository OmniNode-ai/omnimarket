# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A front page older than 15 minutes posts one alert, from a tick that does not depend on the publisher (OMN-26662)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
)
from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit


def _copy(host: AlarmHost) -> Path:
    site = host.options.registry_root / ".claude_scratch/factory-floor/published"
    site.mkdir(parents=True, exist_ok=True)
    return site / "floor-simple.json"


def _publish(host: AlarmHost, written: datetime) -> None:
    _copy(host).write_text(
        json.dumps({"generated_at": written.strftime("%Y-%m-%dT%H:%M:%SZ")})
    )


def test_a_page_no_longer_written_raises_once_and_recovers(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path)
    _publish(host, HOST_NOW)

    fresh = host.tick()
    assert "front_page=FRESH" in fresh.summary
    assert host.posts("FRONT PAGE STALE") == []

    for _ in range(4):
        host.tick()
    assert len(host.posts("FRONT PAGE STALE")) == 1

    for _ in range(6):
        _publish(host, HOST_NOW + timedelta(minutes=host.minute + 5))
        host.tick()
    assert len(host.posts("RECOVERED front-page-stale")) == 1
    assert len(host.posts("FRONT PAGE STALE")) == 1


def test_a_copy_that_cannot_be_read_raises(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path)
    _copy(host)

    assert "front_page=STALE" in host.tick().summary
    assert len(host.posts("no readable published copy")) == 1


def test_a_host_that_publishes_no_page_watches_none(tmp_path: Path) -> None:
    assert "front_page" not in AlarmHost(tmp_path).tick().summary


def test_lost_delivery_state_does_not_reraise_from_ledger_row(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path)
    _publish(host, HOST_NOW)
    host.tick()
    for _ in range(4):
        host.tick()
    assert len(host.posts("FRONT PAGE STALE")) == 1
    # Only the ledger's FRICTION row now remembers the alarm.
    host.options.delivery_state_file.unlink()
    host.tick()
    assert len(host.posts("FRONT PAGE STALE")) == 1
    ledger_rows = [
        line
        for line in host.ledger.read_text(encoding="utf-8").splitlines()
        if "class=front-page-stale" in line
    ]
    assert len(ledger_rows) == 1


def test_a_timestamp_without_a_zone_is_unreadable(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path)
    _copy(host).write_text(json.dumps({"generated_at": "2027-01-01T10:00:00"}))
    assert "front_page=STALE" in host.tick().summary
    assert len(host.posts("no readable published copy")) == 1
