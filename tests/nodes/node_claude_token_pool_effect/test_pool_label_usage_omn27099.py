# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool keeps the usage each label reports, and shows it per label (OMN-27099).

A lane's stream reports the share of a usage window a login has used. ``record-usage`` stores it on
the label, ``status --usage`` prints one line per label, and the stored rows are the usage verdict
compute's own readings. A label that ran a lane and shows no reading is named as missing.

Every token here is fake, assembled at run time so no scanner reads one in the source.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.models.model_pool_label_reading import ModelPoolLabelReading
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as cli,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    ClaudeTokenPoolRefusedError,
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_command_line import (
    HandlerPoolCommandLine,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool_command_line import (
    ModelPoolCommandLineRequest,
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
    assert "weekly_reset=2027-01-01T12:00:00Z" in lines[0]
    written = "".join(
        path.read_text(encoding="utf-8")
        for path in tmp.rglob("*.json")
        if path.is_file()
    )
    assert "acct-a" in written
    assert "sk-ant-" not in written + "\n".join(lines)

    # a report that states neither share nor reset is stored all the same, holding
    # neither, and the call is no refusal
    bare = ["record-usage", "--label", "acct-b", "--window", "seven_day"]
    assert cli.main(bare, handler=handler) == 0
    bare_status = op(handler, "status")
    reading = {r.label: r for r in bare_status.readings}["acct-b"]
    assert reading.seven_day_utilization is None
    assert reading.seven_day_resets_at is None
    assert "weekly_used=unread weekly_reset=none" in line_of(bare_status, "acct-b")


def reading_of(result: ModelClaudeTokenPoolResult, label: str) -> ModelPoolLabelReading:
    return {r.label: r for r in result.readings}[label]


def test_status_usage_without_a_handed_in_pool_prints_one_line_per_label(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    handler, _, _ = rig
    record(handler, 0.42)

    def overlay_status() -> None:
        raise AssertionError("status --usage took the overlay status path")

    monkeypatch.setattr(cli, "HandlerClaudeTokenPool", lambda **_kw: handler)
    monkeypatch.setattr(cli, "run_status", overlay_status)

    assert cli.main(["status", "--usage"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [x.split()[:3] for x in lines] == [
        ["claude-pool-usage", "host=host-a", "label=acct-a"],
        ["claude-pool-usage", "host=host-a", "label=acct-b"],
    ]
    assert "weekly_used=42%" in lines[0]


def test_json_is_printed_when_both_json_and_usage_are_asked(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    handler, _, _ = rig
    record(handler, 0.42)

    assert cli.main(["status", "--usage", "--json"], handler=handler) == 0

    printed = json.loads(capsys.readouterr().out)
    assert [r["label"] for r in printed["readings"]] == ["acct-a", "acct-b"]


def test_the_read_age_is_the_seconds_since_the_reading(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.42)
    clock.at = T0 + timedelta(seconds=754)

    status = op(handler, "status")

    assert " read_age_s=754 " in line_of(status, "acct-a")
    unreported = line_of(status, "acct-b")
    assert " read_age_s=none " in unreported
    assert "weekly_used=unread weekly_reset=none" in unreported
    assert "five_hour_used=unread five_hour_reset=none" in unreported


def test_the_oldest_share_dates_a_reading_of_two_windows(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.42)
    clock.at = T0 + timedelta(minutes=5)

    status = record(
        handler, 0.07, window="five_hour", resets_at=T0 + timedelta(hours=4)
    )

    reading = reading_of(status, "acct-a")
    assert reading.read_at == T0
    assert " read_age_s=300 " in line_of(status, "acct-a")
    assert reading.five_hour_utilization == 0.07
    assert reading.five_hour_resets_at == T0 + timedelta(hours=4)


def test_a_share_whose_window_reset_does_not_date_the_reading(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.42, resets_at=T0 + timedelta(hours=1))
    clock.at = T0 + timedelta(hours=2)

    status = record(
        handler, 0.07, window="five_hour", resets_at=T0 + timedelta(hours=6)
    )

    assert reading_of(status, "acct-a").read_at == clock.at
    assert "weekly_used=reset_passed" in line_of(status, "acct-a")


@pytest.mark.parametrize("second_window", ["seven_day", "five_hour"])
def test_with_no_share_the_newest_report_dates_the_reading(
    rig: Rig, second_window: str
) -> None:
    handler, clock, _ = rig
    record(handler, None)
    clock.at = T0 + timedelta(minutes=5)

    status = record(handler, None, window=second_window)

    assert reading_of(status, "acct-a").read_at == clock.at
    assert " read_age_s=0 " in line_of(status, "acct-a")


def test_a_report_with_neither_share_nor_reset_keeps_both(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.42)
    clock.at = T0 + timedelta(minutes=5)

    status = record(handler, None, resets_at=None)

    reading = reading_of(status, "acct-a")
    assert (
        reading.seven_day_utilization,
        reading.seven_day_resets_at,
        reading.read_at,
    ) == (0.42, RESET, T0)
    assert "weekly_reset=2027-01-01T12:00:00Z" in line_of(status, "acct-a")


def test_a_reading_carries_the_limited_mark_until_it_passes(rig: Rig) -> None:
    handler, clock, _ = rig
    op(handler, "mark_limited", label="acct-a", seconds=3600)

    marked = op(handler, "status")

    assert reading_of(marked, "acct-a").limited_until == T0 + timedelta(hours=1)
    assert reading_of(marked, "acct-b").limited_until is None

    clock.at = T0 + timedelta(hours=1, seconds=1)
    assert reading_of(op(handler, "status"), "acct-a").limited_until is None


def test_a_reading_carries_the_revoked_mark(rig: Rig) -> None:
    handler, _, _ = rig
    op(handler, "mark_revoked", label="acct-a")

    status = op(handler, "status")

    assert reading_of(status, "acct-a").revoked is True
    assert reading_of(status, "acct-b").revoked is False


def test_a_report_without_a_window_is_refused(rig: Rig) -> None:
    handler, _, _ = rig
    with pytest.raises(ClaudeTokenPoolRefusedError):
        op(handler, "record_usage", label="acct-a", utilization=0.42)


def test_an_operation_that_asks_for_no_usage_answers_none(rig: Rig) -> None:
    handler, _, _ = rig
    record(handler, 0.42)

    result = op(handler, "resolve")

    assert result.readings == ()
    assert result.usage_lines == ()


def test_a_share_is_reset_passed_at_the_reset_instant(rig: Rig) -> None:
    handler, clock, _ = rig
    record(handler, 0.97)
    clock.at = RESET

    assert "weekly_used=reset_passed" in line_of(op(handler, "status"), "acct-a")


def test_a_share_is_printed_as_the_nearest_percent(rig: Rig) -> None:
    handler, _, _ = rig
    status = record(handler, 0.29)

    assert "weekly_used=29%" in line_of(status, "acct-a")


def test_only_a_used_label_with_no_report_is_named_missing(rig: Rig) -> None:
    handler, _, _ = rig
    assert op(handler, "resolve").chosen == "acct-a"

    before = line_of(op(handler, "status"), "acct-a")
    assert before.endswith(" reading=missing lanes_started=1")

    after = line_of(record(handler, 0.42), "acct-a")
    assert "reading=missing" not in after


@pytest.mark.parametrize(
    "fields",
    [
        {"window": "seven_day", "utilization": -0.1},
        {"window": "monthly", "utilization": 0.5},
        {"window": "seven_day", "resets_at": datetime(2026, 12, 29, 12, 0)},
    ],
)
def test_a_report_the_request_cannot_hold_is_refused(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ModelClaudeTokenPoolRequest(operation="record_usage", label="acct-a", **fields)


def parsed(*argv: str) -> dict[str, str | float | bool | None]:
    return (
        HandlerPoolCommandLine().handle(ModelPoolCommandLineRequest(argv=argv)).values
    )


STATUS_DEFAULTS = {
    "verb": "status",
    "json": False,
    "show_labels": False,
    "usage": False,
    "entries": False,
}


@pytest.mark.parametrize(
    ("argv", "values"),
    [
        (("add", "--label", "l"), {"label": "l", "force": False}),
        (("add", "--label", "l", "--force"), {"label": "l", "force": True}),
        (("resolve",), {"drain_labels": "", "lanes": None}),
        (
            ("resolve", "--drain-labels", "a,b", "--lanes", "a=1"),
            {"drain_labels": "a,b", "lanes": "a=1"},
        ),
        (("export", "--label", "l"), {"label": "l", "name": None}),
        (("export", "--label", "l", "--name", "N"), {"label": "l", "name": "N"}),
        (
            ("mark-limited", "--label", "l", "--seconds", "5"),
            {"label": "l", "actor": None, "seconds": 5.0, "exact": False},
        ),
        (
            (
                "mark-limited",
                "--label",
                "l",
                "--seconds",
                "5",
                "--actor",
                "who",
                "--exact",
            ),
            {"label": "l", "actor": "who", "seconds": 5.0, "exact": True},
        ),
        (
            ("record-usage", "--label", "l", "--window", "five_hour"),
            {
                "label": "l",
                "window": "five_hour",
                "utilization": None,
                "resets_at": None,
            },
        ),
        (
            (
                "record-usage",
                "--label",
                "l",
                "--window",
                "seven_day",
                "--utilization",
                "0.5",
                "--resets-at",
                "100",
            ),
            {
                "label": "l",
                "window": "seven_day",
                "utilization": 0.5,
                "resets_at": 100.0,
            },
        ),
        (
            ("mark-revoked", "--label", "l"),
            {"label": "l", "actor": None, "evidence_stdin": False},
        ),
        (
            ("mark-revoked", "--label", "l", "--actor", "who", "--evidence-stdin"),
            {"label": "l", "actor": "who", "evidence_stdin": True},
        ),
        (("reorder", "--labels", "a,b"), {"labels": "a,b"}),
        (("release",), {}),
        (("tick", "--host", "h"), {"host": "h", "dry_run": False}),
        (("tick", "--host", "h", "--dry-run"), {"host": "h", "dry_run": True}),
        (
            ("assign", "--host", "h", "--label", "l"),
            {"host": "h", "label": "l", "dry_run": False},
        ),
        (
            ("assign", "--host", "h", "--label", "l", "--dry-run"),
            {"host": "h", "label": "l", "dry_run": True},
        ),
        (("login", "--host", "h"), {"host": "h", "record": False}),
        (("login", "--host", "h", "--record"), {"host": "h", "record": True}),
        (("status",), STATUS_DEFAULTS),
        (
            ("status", "--json", "--labels", "--usage", "--entries"),
            {
                "json": True,
                "show_labels": True,
                "usage": True,
                "entries": True,
            },
        ),
    ],
)
def test_each_verb_of_the_command_line_parses_to_its_values(
    argv: tuple[str, ...], values: dict[str, object]
) -> None:
    assert parsed(*argv) == {"verb": argv[0], **values}


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("add",),
        ("export",),
        ("mark-limited", "--seconds", "5"),
        ("mark-limited", "--label", "l"),
        ("record-usage", "--window", "seven_day"),
        ("record-usage", "--label", "l"),
        ("record-usage", "--label", "l", "--window", "monthly"),
        ("mark-revoked",),
        ("reorder",),
        ("tick",),
        ("assign", "--label", "l"),
        ("assign", "--host", "h"),
        ("login",),
    ],
)
def test_a_call_the_command_line_cannot_parse_is_refused(
    argv: tuple[str, ...],
) -> None:
    with pytest.raises(SystemExit):
        parsed(*argv)
