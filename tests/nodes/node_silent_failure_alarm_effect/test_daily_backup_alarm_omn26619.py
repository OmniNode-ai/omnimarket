# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unbacked daily ledger backup posts one message, and one when the check passes (OMN-26619 AC15)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit


def _check_row(host: AlarmHost, outcome: str, alert: str) -> None:
    host.seed(
        f"{host.stamp()} | STATUS | lane=ledger-daily-snapshot | src=ledger-daily-snapshot | "
        f"outcome={outcome} | alert={alert} | stores=settings_store:store-not-declared:none | checked"
    )


def test_a_raised_backup_check_is_one_message_until_the_check_passes(
    tmp_path: Path,
) -> None:
    host = AlarmHost(tmp_path, watch_daily_backup=True)
    _check_row(host, "stores-stale", "raised")

    first = host.tick()

    assert "daily_backup=UNBACKED" in first.summary
    assert len(host.posts("DAILY BACKUP")) == 1
    assert "stores-stale" in host.posts("DAILY BACKUP")[0]

    _check_row(host, "stores-stale", "raised")
    host.tick()
    assert len(host.posts("DAILY BACKUP")) == 1

    _check_row(host, "copy-fresh", "none")
    for _ in range(6):
        host.tick()

    assert len(host.posts("RECOVERED daily-backup")) == 1
    assert len(host.posts("DAILY BACKUP")) == 1


def test_a_window_with_no_check_row_is_raised_as_unread(tmp_path: Path) -> None:
    host = AlarmHost(tmp_path, watch_daily_backup=True)

    result = host.tick()

    assert "daily_backup=UNKNOWN" in result.summary
    assert "no daily backup check row" in host.posts("DAILY BACKUP")[0]
