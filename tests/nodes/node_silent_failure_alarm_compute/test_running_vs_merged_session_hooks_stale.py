# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A running session that began before the plugin tree's hooks changed is a running-vs-merged surface (OMN-23275).

The drift check reads running ``claude`` sessions (pid, start time) and the mtime of the plugin tree's
hooks/hooks.json; a session older than 15 minutes that began before that change is one drift item of kind
``claude-session``. The alarm names it ``session-hooks-stale:<pid>`` with the fix.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_running_vs_merged_alarm import (
    HandlerRunningVsMergedAlarm,
    request_from_fleet,
)

NOW = datetime.fromisoformat("2026-12-15T14:00:00+00:00")


def _item(pid: int, first_seen: str, kind: str = "claude-session") -> dict[str, str]:
    return {
        "key": f"claude-session:{pid}",
        "kind": kind,
        "observed": f"{pid} started 2026-12-15T10:41:00Z, plugin tree changed 2026-12-15T13:10:00Z",
        "first_seen_at": first_seen,
        "verdict": "DRIFT",
    }


def _result(*items: dict[str, str]):
    fleet = {
        "folded_at": "2026-12-15T14:00:00Z",
        "hosts": [{"host": "alpha", "open": list(items)}],
    }
    return HandlerRunningVsMergedAlarm().handle(request_from_fleet(fleet, NOW))


def test_an_old_session_is_one_finding_and_a_fresh_one_is_none() -> None:
    result = _result(
        _item(111, "2026-12-15T12:00:00Z"),
        _item(222, "2026-12-15T13:50:00Z"),
    )
    assert result.state == "MISSING"
    assert [f.loop for f in result.findings] == [
        "running-vs-merged:session-hooks-stale:111"
    ]
    finding = result.findings[0]
    assert "111 started 2026-12-15T10:41:00Z" in finding.why
    assert "plugin tree changed 2026-12-15T13:10:00Z" in finding.why
    assert "restart the session or run /reload-plugins" in finding.fix


def test_control_another_kind_is_not_named_a_stale_session() -> None:
    assert _result(_item(111, "2026-12-15T12:00:00Z", kind="other")).state == "OK"
