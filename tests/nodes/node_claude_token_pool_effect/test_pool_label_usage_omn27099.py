# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool keeps the usage each label reports, and shows it per label (OMN-27099).

A lane's stream reports the share of a usage window a login has used. ``record-usage`` stores it on
the label, ``status --usage`` prints one line per label, and the stored rows are the usage verdict
compute's own readings. A label that ran a lane and shows no reading is named as missing.

Every token here is fake, assembled at run time so no scanner reads one in the source.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as cli,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    ClaudeTokenPoolRefusedError,
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.handlers.handler_pool_usage_verdict import (
    HandlerPoolUsageVerdict,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.models import (
    ModelPoolUsagePolicy,
    ModelPoolUsageRequest,
    ModelPoolUsageWindowPolicy,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
RESET = T0 + timedelta(days=3)


def fake_token(seed: str) -> str:
    return "sk-ant-" + "oat01-" + (seed * 64)[:96]


class Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


Rig = tuple[HandlerClaudeTokenPool, Clock, Path]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    clock = Clock()
    handler = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp_path / "store" / "evidence.sqlite"),
        status_path=tmp_path / "cache" / "claude-token-pool.json",
        host="host-a",
        now=clock,
    )
    for label, seed in (("acct-a", "a"), ("acct-b", "b")):
        handler.handle(
            ModelClaudeTokenPoolRequest(
                operation="add",
                label=label,
                setup_token_output=SecretStr(fake_token(seed)),
            )
        )
    return handler, clock, tmp_path


def op(
    handler: HandlerClaudeTokenPool, operation: str, **kw: object
) -> ModelClaudeTokenPoolResult:
    return handler.handle(ModelClaudeTokenPoolRequest(operation=operation, **kw))


def record(
    handler: HandlerClaudeTokenPool,
    utilization: float | None,
    *,
    label: str = "acct-a",
    window: str = "seven_day",
    resets_at: datetime | None = RESET,
) -> ModelClaudeTokenPoolResult:
    return op(
        handler,
        "record_usage",
        label=label,
        window=window,
        utilization=utilization,
        resets_at=resets_at,
    )


def line_of(result: ModelClaudeTokenPoolResult, label: str) -> str:
    (line,) = [x for x in result.usage_lines if f" label={label} " in x]
    return line


def test_a_label_that_ran_a_lane_shows_its_reading(rig: Rig) -> None:
    handler, clock, _ = rig
    assert op(handler, "resolve").chosen == "acct-a"
    # Far under the share at which a login is marked limited: it is stored all the same.
    record(handler, 0.42)
    clock.at = T0 + timedelta(days=2, seconds=90)

    status = op(handler, "status")

    line = line_of(status, "acct-a")
    assert "weekly_used=42%" in line
    assert "weekly_reset=2027-01-01T12:00:00Z" in line
    assert "login_age_days=2" in line
    assert "reading=missing" not in line
    reading = {r.label: r for r in status.readings}["acct-a"]
    assert reading.seven_day_utilization == 0.42
    assert reading.seven_day_resets_at == RESET
    assert reading.read_at == T0


def test_a_label_that_ran_a_lane_and_reported_nothing_is_named(rig: Rig) -> None:
    handler, _, _ = rig
    op(handler, "resolve")

    status = op(handler, "status")

    assert "reading=missing" in line_of(status, "acct-a")
    # a label no lane ran on has no reading to miss
    assert "reading=missing" not in line_of(status, "acct-b")
    assert "weekly_used=unread" in line_of(status, "acct-b")


def test_every_report_replaces_the_read_time(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.10)
    clock.at = T0 + timedelta(minutes=5)

    status = record(handler, 0.11)

    reading = {r.label: r for r in status.readings}["acct-a"]
    assert (reading.seven_day_utilization, reading.read_at) == (0.11, clock.at)
    assert "read_age_s=0" in line_of(status, "acct-a")


def test_a_report_without_a_share_keeps_the_share_of_the_same_window(
    rig: Rig,
) -> None:
    handler, clock, _ = rig
    record(handler, 0.42)
    clock.at = T0 + timedelta(minutes=5)

    same = record(handler, None)
    reading = {r.label: r for r in same.readings}["acct-a"]
    # the share is as old as the report that stated it, never re-dated by one that did not
    assert (reading.seven_day_utilization, reading.read_at) == (0.42, T0)

    later = record(handler, None, resets_at=RESET + timedelta(days=7))
    reading = {r.label: r for r in later.readings}["acct-a"]
    assert reading.seven_day_utilization is None
    assert reading.seven_day_resets_at == RESET + timedelta(days=7)
    assert "weekly_used=unread" in line_of(later, "acct-a")


def test_a_share_is_not_shown_after_its_window_reset(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.97)
    clock.at = RESET + timedelta(seconds=1)

    assert "weekly_used=reset_passed" in line_of(op(handler, "status"), "acct-a")


def test_the_two_windows_are_kept_apart(rig: Rig) -> None:
    handler, _, _ = rig
    record(handler, 0.42)
    status = record(
        handler, 0.07, window="five_hour", resets_at=T0 + timedelta(hours=4)
    )

    line = line_of(status, "acct-a")
    assert "weekly_used=42%" in line
    assert "five_hour_used=7%" in line


def test_the_rows_are_the_usage_verdict_computes_readings(rig: Rig) -> None:
    handler, _, _ = rig
    record(handler, 0.42)
    record(handler, 0.91, label="acct-b")
    status = op(handler, "status")
    window = ModelPoolUsageWindowPolicy(drain_at=0.8, limited_at=0.98)

    verdicts = HandlerPoolUsageVerdict().handle(
        ModelPoolUsageRequest(
            now=T0,
            policy=ModelPoolUsagePolicy(
                five_hour=window, weekly=window, max_reading_age_seconds=900
            ),
            readings=status.readings,
            correlation_id=uuid.UUID(int=1),
        )
    )

    assert {u.label: u.verdict for u in verdicts.labels} == {
        "acct-a": "ok",
        "acct-b": "drain",
    }


def test_a_share_outside_zero_to_one_is_refused(rig: Rig) -> None:
    with pytest.raises(ValidationError):
        ModelClaudeTokenPoolRequest(
            operation="record_usage",
            label="acct-a",
            window="seven_day",
            utilization=42,
        )


def test_a_label_the_pool_does_not_hold_is_refused(rig: Rig) -> None:
    handler, _, _ = rig
    with pytest.raises(ClaudeTokenPoolRefusedError):
        record(handler, 0.42, label="acct-z")


def test_replacing_a_token_drops_the_old_logins_reading(rig: Rig) -> None:
    handler, _, _ = rig
    record(handler, 0.42)
    op(
        handler,
        "add",
        label="acct-a",
        force=True,
        setup_token_output=SecretStr(fake_token("c")),
    )

    assert "weekly_used=unread" in line_of(op(handler, "status"), "acct-a")


def test_the_command_line_records_and_prints_one_line_per_label(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    handler, _, tmp = rig
    argv = ["record-usage", "--label", "acct-a", "--window", "seven_day"]
    argv += ["--utilization", "0.42", "--resets-at", str(RESET.timestamp())]
    assert cli.main(argv, handler=handler) == 0
    capsys.readouterr()

    assert cli.main(["status", "--usage"], handler=handler) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [x.split()[2] for x in lines] == ["label=acct-a", "label=acct-b"]
    assert "weekly_used=42%" in lines[0]
    written = "".join(
        path.read_text(encoding="utf-8")
        for path in tmp.rglob("*.json")
        if path.is_file()
    )
    assert "acct-a" in written
    assert "sk-ant-" not in written + "\n".join(lines)
