# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A posted condition that ends posts one recovery message; one never posted here posts none (OMN-26619 AC13)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
)
from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit


def _merges(host: AlarmHost, count: int) -> None:
    """The PR watcher state: open PRs, and ``count`` merges inside the hour before the next tick."""
    path = host.options.watcher_state
    assert path is not None
    at = HOST_NOW + timedelta(minutes=host.minute + 1)
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(
        json.dumps(
            {
                "last_tick": stamp,
                "prs": {"a#1": {"facts": {"state": "OPEN", "draft": False}}},
                "merges": {str(n): {"merged_at": stamp} for n in range(count)},
            }
        )
    )


def test_an_hour_without_merges_posts_once_and_says_once_when_it_ends(
    tmp_path: Path,
) -> None:
    host = AlarmHost(tmp_path, min_merges_per_hour=5)
    _merges(host, 0)
    host.tick()
    _merges(host, 0)
    host.tick()
    assert len(host.posts("THROUGHPUT RESULTS")) == 1
    assert host.posts("RECOVERED") == []

    for _ in range(6):
        _merges(host, 6)
        host.tick()

    assert len(host.posts("RECOVERED throughput-results")) == 1
    assert len(host.posts("THROUGHPUT RESULTS")) == 1


def test_an_alert_that_never_reached_the_channel_has_no_recovery_message(
    tmp_path: Path,
) -> None:
    host = AlarmHost(tmp_path, min_merges_per_hour=5)
    lib = host.options.alert_lib
    assert lib is not None
    working = lib.read_text()
    lib.write_text("alert_channel_alarm() { return 1; }\n")
    _merges(host, 0)
    host.tick()
    for _ in range(6):
        _merges(host, 6)
        host.tick()
    lib.write_text(working)
    _merges(host, 6)
    host.tick()

    assert host.posts("RECOVERED") == []
    assert host.posts("THROUGHPUT RESULTS") == []
