# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A landing controller that refuses three ticks in a row alarms once, naming the kind (OMN-26483)."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.nodes.node_failure_alarm_router_effect import handler as handler_module
from omnimarket.nodes.node_failure_alarm_router_effect.handler import (
    ROUTER_LANE,
    HandlerFailureAlarmRouter,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelFailureAlarmRequest,
)
from tests.nodes.node_failure_alarm_router_effect.helpers import (
    REFUSAL,
    FakePorts,
    base_rows,
    tick,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).parent / "fixtures" / "controller_ticks_2026_11_22_incident.json"
)


def _fire(ports: FakePorts, now: str):
    request = ModelFailureAlarmRequest(
        now=datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(UTC)
    )
    return HandlerFailureAlarmRouter(ports=ports).handle(request)


def test_controller_refusal_alarm_three_refused_ticks_write_one_alarm_and_one_msg() -> (
    None
):
    ports = FakePorts(base_rows())
    ports.ticks = [
        tick("2026-11-22T17:43:00Z", 1),
        tick("2026-11-22T17:48:00Z", 2, refusal=REFUSAL),
        tick("2026-11-22T17:53:00Z", 3, refusal=REFUSAL),
    ]
    assert _fire(ports, "2026-11-22T17:54:00Z").alarms == ()
    ports.ticks.append(tick("2026-11-22T17:58:00Z", 4, refusal=REFUSAL))
    result = _fire(ports, "2026-11-22T17:59:00Z")
    assert [a.cause for a in result.alarms] == ["controller-refusal:landing-controller"]
    alarm = result.alarms[0]
    assert alarm.kind == REFUSAL
    assert alarm.first_at == "2026-11-22T17:48:00Z"
    status = [r for _, rows in ports.appends for r in rows if " | STATUS | " in r]
    msgs = [r for _, rows in ports.appends for r in rows if " | MSG | " in r]
    assert len(status) == 1
    assert len(msgs) == 1
    assert REFUSAL in status[0]
    assert "2026-11-22T17:48:00Z" in status[0]
    assert REFUSAL in msgs[0]
    assert "2026-11-22T17:48:00Z" in msgs[0]
    # A fourth and fifth refused tick write none.
    for n, ts in ((5, "2026-11-22T18:03:00Z"), (6, "2026-11-22T18:08:00Z")):
        ports.ticks.append(tick(ts, n, refusal=REFUSAL))
        assert _fire(ports, ts).alarms == ()
    assert len(ports.appends) == 1
    assert len(ports.pushed) == 1


def test_controller_refusal_alarm_two_refused_ticks_do_not_alarm() -> None:
    ports = FakePorts(base_rows())
    ports.ticks = [
        tick("2026-11-22T17:48:00Z", 2, refusal=REFUSAL),
        tick("2026-11-22T17:53:00Z", 3, refusal=REFUSAL),
        tick("2026-11-22T17:58:00Z", 4),
        tick("2026-11-22T18:03:00Z", 5, refusal=REFUSAL),
    ]
    assert _fire(ports, "2026-11-22T18:04:00Z").alarms == ()
    assert ports.appends == []
    assert ports.pushed == []


def test_controller_refusal_resolved_first_deciding_tick_writes_one_resolved_row() -> (
    None
):
    ports = FakePorts(base_rows())
    ports.ticks = [
        tick("2026-11-22T17:48:00Z", 2, refusal=REFUSAL),
        tick("2026-11-22T17:53:00Z", 3, refusal=REFUSAL),
        tick("2026-11-22T17:58:00Z", 4, refusal=REFUSAL),
    ]
    _fire(ports, "2026-11-22T17:59:00Z")
    ports.ticks.append(tick("2026-11-22T18:51:00Z", 5, status="DEGRADED"))
    result = _fire(ports, "2026-11-22T18:52:00Z")
    assert len(result.resolved) == 1
    assert result.resolved[0].lasted_minutes == 63
    rows = [r for _, rows in ports.appends[1:] for r in rows]
    assert len(rows) == 1
    parsed = parse_row(rows[0])
    assert parsed is not None
    assert parsed.value("alarm") == "failure-cause-resolved"
    assert parsed.value("lasted_minutes") == "63"
    # A second deciding tick writes no second resolved row.
    ports.ticks.append(tick("2026-11-22T18:56:00Z", 6, status="DEGRADED"))
    assert _fire(ports, "2026-11-22T18:57:00Z").resolved == ()
    assert len(ports.appends) == 2


def test_controller_refusal_incident_replay_2026_11_22() -> None:
    """The 17:48Z to 18:51Z refusal run replayed tick by tick: one alarm, one resolved row, no repeats."""
    lines = json.loads(FIXTURE.read_text(encoding="utf-8"))["lines"]
    ports = FakePorts(base_rows())
    alarms = resolved = 0
    for end in range(1, len(lines) + 1):
        ports.ticks = lines[:end]
        stamp = json.loads(lines[end - 1])["ts"]
        result = _fire(ports, stamp)
        alarms += len(result.alarms)
        resolved += len(result.resolved)
    assert alarms == 1
    assert resolved == 1
    assert len(ports.pushed) == 1
    alarm_row = next(
        r for _, rows in ports.appends for r in rows if "alarm=failure-cause |" in r
    )
    assert "first_at=2026-11-22T17:48:" in alarm_row
    assert REFUSAL in alarm_row
    resolved_row = next(
        r for _, rows in ports.appends for r in rows if "failure-cause-resolved" in r
    )
    assert "lasted_minutes=" in resolved_row


def test_controller_refusal_drill_alarm_within_fifteen_minutes_of_first_refused_tick() -> (
    None
):
    """The AC4 drill's shape: an empty rows source makes every tick a refusal; the third tick alarms.

    The controller ticks about every five minutes, so the third refused tick is ten minutes after the
    first. The live drill on the controller host is read on 2026-11-29 (see the PR body for its command).
    """
    ports = FakePorts(base_rows())
    first = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
    alarm_at = None
    for n in range(6):
        at = first.replace(minute=5 * n)
        ports.ticks.append(tick(at.strftime("%Y-%m-%dT%H:%M:%SZ"), n, refusal=REFUSAL))
        if _fire(ports, at.strftime("%Y-%m-%dT%H:%M:%SZ")).alarms and alarm_at is None:
            alarm_at = at
    assert alarm_at is not None
    assert (alarm_at - first).total_seconds() <= 15 * 60


# The fake writer keeps the ledger host's rule: a row without a req= cell of the sent request id is refused.
_WRITER = """#!{python}
import pathlib, sys, time
log = pathlib.Path({log!r})
refuse = pathlib.Path({refuse!r})
argv = sys.argv[1:]
request_id = argv[argv.index("--request-id") + 1]
lane = argv[argv.index("--lane") + 1]
rows = sys.stdin.read()
if pathlib.Path({slow!r}).exists():
    time.sleep(8)
if refuse.exists():
    sys.stderr.write(refuse.read_text(encoding="utf-8") or "the ledger host refused the row: no workspace root")
    sys.exit(1)
if any(f"| req={{request_id}}" not in row for row in rows.split("\\n")):
    sys.stderr.write("the ledger host refused the row: no req= cell of its request id")
    sys.exit(1)
with pathlib.Path({calls!r}).open("a", encoding="utf-8") as sink:
    sink.write(f"{{lane}} {{request_id}}\\n")
with log.open("a", encoding="utf-8") as sink:
    sink.write(rows + "\\n")
"""


class _Host:
    """The real command ports over a fake declared writer, with rows, ticks and the push channel in memory."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.written = tmp_path / "written.rows"
        self.refuse = tmp_path / "refuse"
        self.slow = tmp_path / "slow"
        self.calls = tmp_path / "calls"
        self.push_down = tmp_path / "push_down"
        writer = tmp_path / "writer"
        writer.write_text(
            _WRITER.format(
                python=sys.executable,
                log=str(self.written),
                refuse=str(self.refuse),
                slow=str(self.slow),
                calls=str(self.calls),
            ),
            encoding="utf-8",
        )
        writer.chmod(0o755)
        monkeypatch.setenv("ONEX_LEDGER_BUS_APPEND_COMMAND", str(writer))
        self.ticks = tmp_path / "ticks.jsonl"
        self.rows = tmp_path / "ledger.md"
        self.pushes = tmp_path / "pushes"
        push = tmp_path / "push"
        push.write_text(
            f'#!/bin/sh\n[ -e "{self.push_down}" ] && exit 1\n'
            f'printf "%s\\n" "$1" >> "{self.pushes}"\n',
            encoding="utf-8",
        )
        push.chmod(0o755)
        self.router = HandlerFailureAlarmRouter()
        # The overlay's own writer command is one the ledger host refuses.
        self.request = ModelFailureAlarmRequest(
            ledger_rows_file=str(self.rows),
            controller_ticks_path=str(self.ticks),
            alert_command=str(push),
            ledger_append_command="false",
            job_runs_command="true",
        )

    def pushed(self, words: str) -> list[str]:
        return [x for x in self.lines(self.pushes) if words in x]

    def fire(self, n: int, *, refusal: str | None = REFUSAL):
        stamp = f"2026-11-22T{17 + (48 + 5 * n) // 60}:{(48 + 5 * n) % 60:02d}:00Z"
        with self.ticks.open("a", encoding="utf-8") as sink:
            sink.write(tick(stamp, n, refusal=refusal) + "\n")
        self.rows.write_text(
            "\n".join([*base_rows(), *self.lines(self.written)]) + "\n",
            encoding="utf-8",
        )
        now = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return self.router.handle(self.request.model_copy(update={"now": now}))

    @staticmethod
    def lines(path: Path) -> list[str]:
        if not path.exists():
            return []
        return [x for x in path.read_text(encoding="utf-8").splitlines() if x]


def test_controller_refusal_alarm_row_goes_through_declared_bus_command_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    for n in range(4):
        host.fire(n)
    written = host.lines(host.written)
    assert len([r for r in written if " | STATUS | " in r]) == 1
    assert len([r for r in written if " | MSG | " in r]) == 1
    assert all(" | req=" in r for r in written)
    pushes = host.lines(host.pushes)
    assert len(pushes) == 1
    assert "inbox message sent to" in pushes[0]


def test_controller_refusal_alarm_refused_write_is_posted_once_and_never_as_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    host.refuse.touch()
    results = [host.fire(n) for n in range(5)]
    pushes = host.lines(host.pushes)
    assert len(pushes) == 1
    assert "inbox message sent" not in pushes[0]
    assert "no workspace root" in pushes[0]
    assert host.lines(host.written) == []
    assert all(r.alarms == () for r in results)
    assert "no workspace root" in results[-1].failures[0]
    # The writer recovers: the next fire writes the one row and MSG and then says sent.
    host.refuse.unlink()
    for n in (5, 6):
        host.fire(n)
    written = host.lines(host.written)
    assert len(written) == 2
    assert len(host.lines(host.pushes)) == 2
    assert "inbox message sent to" in host.lines(host.pushes)[-1]


NOT_WRITTEN = "the ledger writer did not take the row"
NOT_RESOLVED = "no recovery is claimed"
PUSH_ERRORS = [
    OSError("down"),
    RuntimeError("down"),
    ValueError("down"),
    subprocess.TimeoutExpired("push", 1),
]


def test_controller_refusal_alarm_writer_gets_the_row_request_id_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    results = [host.fire(n) for n in range(3)]
    expected = uuid.uuid5(
        uuid.NAMESPACE_URL,
        "onex:failure-alarm:controller-refusal:landing-controller:2026-11-22T17:48:00Z",
    )
    assert results[-1].failures == ()
    assert host.lines(host.calls) == [f"{ROUTER_LANE} {expected}"]
    written = host.lines(host.written)
    assert len(written) == 2
    assert all(f"| req={expected}" in row for row in written)


def test_controller_refusal_resolved_refused_row_is_posted_once_per_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    for n in range(3):
        host.fire(n)
    host.refuse.touch()
    for n in (3, 4):
        result = host.fire(n, refusal=None)
        assert result.resolved == ()
        assert result.failures[0].startswith(
            "controller-refusal:landing-controller resolved row: "
        )
    posts = host.pushed(NOT_RESOLVED)
    assert len(posts) == 1
    assert "controller-refusal landing-controller ended, but" in posts[0]
    assert "no workspace root" in posts[0]
    host.refuse.unlink()
    assert len(host.fire(5, refusal=None).resolved) == 1
    # A second episode whose resolved row is refused is posted again.
    for n in (6, 7, 8):
        host.fire(n)
    host.refuse.touch()
    host.fire(9, refusal=None)
    assert len(host.pushed(NOT_RESOLVED)) == 2


def test_controller_refusal_alarm_refused_write_of_a_second_episode_is_posted_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    host.refuse.touch()
    for n in range(3):
        host.fire(n)
    assert len(host.pushed(NOT_WRITTEN)) == 1
    host.refuse.unlink()
    host.fire(3)
    assert len(host.fire(4, refusal=None).resolved) == 1
    host.refuse.touch()
    for n in (5, 6, 7):
        host.fire(n)
    assert len(host.pushed(NOT_WRITTEN)) == 2


def test_controller_refusal_alarm_failed_post_is_not_remembered_as_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    host.refuse.touch()
    host.push_down.touch()
    for n in range(4):
        host.fire(n)
    assert host.lines(host.pushes) == []
    host.push_down.unlink()
    host.fire(4)
    host.fire(5)
    assert len(host.lines(host.pushes)) == 1
    assert len(host.pushed(NOT_WRITTEN)) == 1


def test_controller_refusal_alarm_long_refusal_reason_is_posted_whole_on_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, monkeypatch)
    host.refuse.write_text(
        "the ledger host refused the row\n" + "x" * 120 + " END-OF-REASON",
        encoding="utf-8",
    )
    result = [host.fire(n) for n in range(3)][-1]
    pushes = host.lines(host.pushes)
    assert len(pushes) == 1
    assert "the ledger host refused the row xxx" in pushes[0]
    assert pushes[0].endswith("END-OF-REASON")
    assert "\n" not in result.failures[0]
    assert result.failures[0].endswith("END-OF-REASON")


def test_controller_refusal_alarm_writer_that_does_not_answer_is_cut_at_the_command_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler_module, "COMMAND_TIMEOUT_S", 2)
    host = _Host(tmp_path, monkeypatch)
    host.slow.touch()
    result = [host.fire(n) for n in range(3)][-1]
    assert result.alarms == ()
    assert "did not run" in result.failures[0]
    assert host.lines(host.written) == []


def _refused_ports(
    cls: type[FakePorts] = FakePorts,
    *,
    rows: list[str] | None = None,
    push_error: Exception | None = None,
) -> FakePorts:
    ticks = [
        tick(f"2026-11-22T18:{minute}:00Z", n, refusal=REFUSAL)
        for n, minute in enumerate(("30", "35", "40"))
    ]
    return cls(rows or base_rows(), ticks, push_error=push_error)


class _RefusingPorts(FakePorts):
    def append(self, request_id: str, rows: list[str]) -> None:
        raise RuntimeError("ledger writer refused: no workspace root")


@pytest.mark.parametrize("error", PUSH_ERRORS, ids=lambda e: type(e).__name__)
def test_controller_refusal_alarm_failed_retry_post_is_named_in_the_result(
    error: Exception,
) -> None:
    ports = _refused_ports(push_error=error)
    router = HandlerFailureAlarmRouter(ports=ports)
    request = ModelFailureAlarmRequest(now=datetime(2026, 11, 22, 19, 0, tzinfo=UTC))
    first = router.handle(request)
    assert first.alarms[0].delivered_to == ("orchestrator-inbox",)
    assert len(first.failures) == 1
    assert first.failures[0].startswith(
        "controller-refusal:landing-controller push: the row was written but the push did not go: "
    )
    second = router.handle(request)
    assert second.alarms == ()
    assert len(second.failures) == 1
    assert second.failures[0].startswith("controller-refusal:landing-controller push: ")
    assert "down" in second.failures[0] or "timed out" in second.failures[0]
    ports._push_error = None
    assert router.handle(request).failures == ()
    router.handle(request)
    assert len(ports.pushed) == 1


@pytest.mark.parametrize("error", PUSH_ERRORS, ids=lambda e: type(e).__name__)
def test_controller_refusal_alarm_refused_write_post_survives_a_push_error(
    error: Exception,
) -> None:
    ports = _refused_ports(_RefusingPorts, push_error=error)
    router = HandlerFailureAlarmRouter(ports=ports)
    request = ModelFailureAlarmRequest(now=datetime(2026, 11, 22, 19, 0, tzinfo=UTC))
    assert router.handle(request).alarms == ()
    ports._push_error = None
    router.handle(request)
    router.handle(request)
    assert len(ports.pushed) == 1
    assert NOT_WRITTEN in ports.pushed[0]


def test_controller_refusal_alarm_two_refused_causes_are_each_posted() -> None:
    refused_lane = (
        "2026-11-22T18:00:00Z | TERMINAL | lane=c16-1450 | ticket=OMN-26122 | outcome=not-started"
        " | the runner stopped after 45 s with status=ledger-refused exit 70"
    )
    ports = _refused_ports(_RefusingPorts, rows=[*base_rows(), refused_lane])
    _fire(ports, "2026-11-22T19:00:00Z")
    assert len(ports.pushed) == 2
    assert sum("ALARM controller-refusal" in x for x in ports.pushed) == 1
    assert sum("ALARM ledger-refused" in x for x in ports.pushed) == 1
    assert not any("inbox message sent" in x for x in ports.pushed)


@pytest.mark.parametrize(
    ("rows", "after_recovery"),
    [
        (base_rows(), ("orchestrator-inbox", "operator-push")),
        (base_rows()[1:], ("operator-push",)),
    ],
    ids=["orchestrator", "no-orchestrator"],
)
def test_controller_refusal_alarm_delivered_to_names_only_what_went(
    rows: list[str], after_recovery: tuple[str, ...]
) -> None:
    down = _fire(
        _refused_ports(rows=rows, push_error=OSError("down")), "2026-11-22T19:00:00Z"
    )
    assert down.alarms[0].delivered_to == after_recovery[:-1]
    up = _fire(_refused_ports(rows=rows), "2026-11-22T19:00:00Z")
    assert up.alarms[0].delivered_to == after_recovery
