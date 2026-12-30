# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A running claude session that began before the plugin tree's hooks changed is drift (OMN-23275)."""

from datetime import UTC, datetime, timedelta

from omnimarket.handlers.handler_host_shell import parse_measurement
from omnimarket.models.model_host_profile import (
    EnumDriftKind,
    ModelClaudeSession,
    ModelHostDriftCheckRequest,
    ModelHostMeasurement,
)
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from tests.unit.nodes.node_host_drift_check_effect.test_host_drift_check import (
    FakeMeasurement,
    load_host,
    matching,
)

NOW = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)
TREE_CHANGED = NOW - timedelta(minutes=40)


def _drift(sessions: tuple[ModelClaudeSession, ...], changed: datetime | None):
    profile = load_host("host-a")
    seen = matching(profile).model_copy(
        update={"claude_sessions": sessions, "plugin_hooks_changed_at": changed}
    )
    return HandlerHostDriftCheck(FakeMeasurement(seen)).handle(
        ModelHostDriftCheckRequest(profile=profile, now=NOW)
    )


def test_one_old_and_one_fresh_session_give_one_finding_for_the_old_one() -> None:
    old = ModelClaudeSession(pid=111, started_at=NOW - timedelta(hours=3))
    fresh = ModelClaudeSession(pid=222, started_at=NOW - timedelta(minutes=5))
    result = _drift((old, fresh), TREE_CHANGED)
    stale = [f for f in result.findings if f.kind is EnumDriftKind.SESSION_HOOKS_STALE]
    assert len(stale) == 1
    assert result.ok is False
    assert stale[0].subject.startswith("111 ")
    assert "restart the session or run /reload-plugins" in stale[0].subject
    assert "222" not in stale[0].subject


def test_a_session_started_after_the_tree_changed_is_not_stale() -> None:
    late = ModelClaudeSession(pid=333, started_at=TREE_CHANGED + timedelta(minutes=5))
    assert _drift((late,), TREE_CHANGED).ok is True


def test_a_session_of_exactly_fifteen_minutes_is_not_stale() -> None:
    edge = ModelClaudeSession(pid=444, started_at=NOW - timedelta(minutes=15))
    changed = NOW - timedelta(minutes=5)
    assert _drift((edge,), changed).ok is True


def test_an_unread_tree_change_time_names_no_session() -> None:
    old = ModelClaudeSession(pid=555, started_at=NOW - timedelta(hours=3))
    assert _drift((old,), None).ok is True


def test_the_measurement_parses_session_rows_and_the_tree_time() -> None:
    profile = load_host("host-a")
    out = "S\t4242\t1765800000\nS\t77\t1765803600\nH\t1765801800\n"
    seen = parse_measurement(profile, out)
    assert isinstance(seen, ModelHostMeasurement)
    assert [(s.pid, int(s.started_at.timestamp())) for s in seen.claude_sessions] == [
        (4242, 1765800000),
        (77, 1765803600),
    ]
    assert seen.plugin_hooks_changed_at == datetime.fromtimestamp(1765801800, UTC)
