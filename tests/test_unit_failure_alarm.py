# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed lab user unit raises one alarm per host and unit through the delivery node (OMN-28112)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.adapter_drift_state_file import FileDriftOpenItems
from omnimarket.models.agent_performance_review.model_agent_performance_review_secret_patterns import (
    mask_credentials,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
    HandlerHostDriftOwnerDispatch,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOwnerRequest,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.runtime_host_drift_owner_dispatch import (
    build_handler as drift_build_handler,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect import (
    runtime_unit_failure_alarm as command,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters import unit_failure_host
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.owner_adapters import (
    delivery_alarm_owners,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.unit_failure_host import (
    SystemdUnitLog,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitLog,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
)
from tests.nodes.node_host_drift_owner_dispatch_effect import support as drift
from tests.nodes.node_host_drift_owner_dispatch_effect.test_store_environment import (
    ENV,
    PLANTED,
    FakeStore,
)

pytestmark = pytest.mark.unit

_NODE = Path(command.__file__).resolve().parent
_TOPIC = "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"


class _Sent:
    """Records what the command publishes; no broker."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str, bytes]] = []

    async def __call__(
        self, *, topic: str, key: str, value: bytes, lane: str, root: Path
    ) -> None:
        self.messages.append((topic, key, value))

    def requests(self) -> list[ModelLabAlarmDeliveryRequest]:
        return [
            ModelLabAlarmDeliveryRequest.model_validate(
                yaml.safe_load(value)["payload"]
            )
            for _, _, value in self.messages
        ]


_ROOT: list[Path] = []


@pytest.fixture(autouse=True)
def _host_root(tmp_path: Path) -> None:
    _ROOT[:] = [tmp_path]


class _NoLog:
    """A host with no readable log for the unit."""

    def read(self, **_: object) -> ModelUnitLog:
        return ModelUnitLog(text="", bounded=False, size=None)


def _run(
    sent: _Sent,
    unit: str,
    *,
    result: str = "exit-code",
    status: str = "1",
    host: str = "example-host",
    log: Path | None = None,
    invocation: str = "",
) -> int:
    return command.main(
        [
            "--unit",
            unit,
            "--host",
            host,
            "--result",
            result,
            "--exit-code",
            "exited",
            "--exit-status",
            status,
            "--bus-lane",
            "dev",
            "--workspace-root",
            str(_ROOT[0]),
            "--invocation-id",
            invocation,
            *(("--error-log", str(log)) if log else ()),
        ],
        send=sent,
        unit_log=SystemdUnitLog(20) if log else _NoLog(),
    )


def _delivery(
    clock: list[datetime] | None = None,
) -> tuple[HandlerLabAlarmDeliver, InMemoryAlarmChannel, InMemoryAlarmLedger]:
    now = clock or [datetime(2026, 1, 1, tzinfo=UTC)]
    overlay: Mapping[str, Any] = yaml.safe_load(
        (_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    channel, ledger = InMemoryAlarmChannel(), InMemoryAlarmLedger()
    handler = HandlerLabAlarmDeliver(
        overlay=ModelDeliveryOverlay.model_validate(
            {**overlay, "repeat_interval_minutes": 1}
        ),
        channel=channel,
        ledger=ledger,
        state=InMemoryDeliveryState(),
        clock=lambda: now[0],
        owners=delivery_alarm_owners(),
    )
    return handler, channel, ledger


def test_failed_unit_publishes_one_request_for_host_and_unit() -> None:
    sent = _Sent()
    assert _run(sent, "onex-example.service") == 0
    (request,) = sent.requests()
    assert sent.messages[0][0] == _TOPIC
    assert request.condition == "lab_unit_failed"
    assert request.outcome is EnumDeliveryCondition.ALARM
    (subject,) = [a.subject for a in request.alarms]
    assert subject.startswith("example-host/onex-example.service#")
    assert "failed" in request.alarms[0].detail


@pytest.mark.parametrize(
    ("unit", "status"),
    [("onex-ledger-file-census.service", "1"), ("onex-disk-watermark.service", "2")],
)
def test_a_declared_finding_exit_is_named_as_a_finding(unit: str, status: str) -> None:
    sent = _Sent()
    assert _run(sent, unit, status=status) == 0
    (request,) = sent.requests()
    assert request.condition == "lab_unit_finding"
    assert "finding" in request.alarms[0].detail


def test_another_exit_of_a_finding_unit_is_a_failed_run() -> None:
    sent = _Sent()
    _run(sent, "onex-disk-watermark.service", status="3")
    _run(sent, "onex-disk-watermark.service", result="timeout", status="2")
    assert [r.condition for r in sent.requests()] == ["lab_unit_failed"] * 2


def test_a_repeated_failure_raises_one_alarm_per_host_and_unit() -> None:
    sent = _Sent()
    for unit in ("onex-a.service", "onex-a.service", "onex-b.service"):
        _run(sent, unit)
    handler, channel, ledger = _delivery()
    for request in sent.requests():
        handler.handle(request)
    assert len(channel.posts) == 2
    assert [row.split(" | ")[1] for row in _rows(ledger)].count("FRICTION") == 2


def test_success_sends_a_recovery_notice_and_ends_only_that_unit() -> None:
    sent = _Sent()
    _run(sent, "onex-a.service")
    _run(sent, "onex-b.service")
    handler, channel, _ = _delivery()
    for request in sent.requests():
        handler.handle(request)
    recovered = _Sent()
    assert _run(recovered, "onex-a.service", result="success", status="0") == 0
    results = [handler.handle(request) for request in recovered.requests()]
    assert [key.split("#")[0] for r in results for key in r.cleared] == [
        "lab_unit_failed:example-host/onex-a.service"
    ]
    assert len(channel.posts) == 3
    assert "Recovered" in channel.posts[-1][1]
    again = _Sent()
    _run(again, "onex-a.service")
    _run(again, "onex-b.service")
    for request in again.requests():
        handler.handle(request)
    assert len(channel.posts) == 4


def test_a_publish_that_fails_exits_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    async def refuse(**_: object) -> None:
        raise OSError("broker refused")

    code = command.main(
        [
            "--unit",
            "onex-a.service",
            "--host",
            "example-host",
            "--result",
            "exit-code",
            "--bus-lane",
            "dev",
            "--workspace-root",
            str(_ROOT[0]),
        ],
        send=refuse,
        unit_log=_NoLog(),
    )
    assert code == command.EXIT_NOT_PUBLISHED
    assert "broker refused" in capsys.readouterr().err


def test_the_contract_grants_the_host_login() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    granted = {
        (grant["principal"], row["name"], row["operation"])
        for grant in contract["broker_acl_grants"]
        for row in grant["grants"]
    }
    for operation in ("WRITE", "DESCRIBE"):
        assert ("${ONEX_ACL_HOST_RECONCILER_PRINCIPAL}", _TOPIC, operation) in granted


def _rows(ledger: InMemoryAlarmLedger) -> list[str]:
    return [row for _, row in ledger.rows]


# The recorded failed-unit row 2026-12-30T17:22:38Z-lab-unit-failed-04c27695, with its host renamed, and the line
# the run wrote to the unit's error log.
_RECORDED = (
    "unit=onex-stop-drill-hourly.service host=example-host invocation=59385f933c05432ba2375a34ec637503 "
    "result=exit-code exit=exited/74"
)
_RECORDED_LINE = (
    "ledger: the ledger did not take the drill's rows (refused, errored or unconfirmed): "
    "0:pending:no receipt in time; 1:pending:no receipt in time"
)
_NOISE = (
    "consumer_idle_bound_unread overlay=runtime_consumer_idle_bound -- every listener keeps "
    "the poll-interval parked bound (OMN-19355)"
)


def _replay(sent: _Sent, log: Path, line: str, invocation: str) -> None:
    fields = dict(part.split("=", 1) for part in _RECORDED.split())
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"{_NOISE}\n{line}\n{_NOISE}\n")
    assert (
        _run(
            sent,
            fields["unit"],
            host=fields["host"],
            result=fields["result"],
            status=fields["exit"].split("/")[1],
            log=log,
            invocation=invocation,
        )
        == 0
    )


def _orders(root: Path, record: dict[str, str] | None = None) -> list[str]:
    """One owner-dispatch pass over the host's record, past the policy's bound: the briefs of the lanes it starts."""
    checker = root / "drift-state.json"
    checker.write_text(json.dumps({"host": "example-host", "open": []}))
    rig = drift.rig((), record=record)
    handler = HandlerHostDriftOwnerDispatch(
        overlay=drift.overlay(),
        items=FileDriftOpenItems(
            checker, also=root / ".onex_state/unit-failure-alarm/open.json"
        ),
        live=rig.live,
        silent=drift.NullSilentHosts(),
        record=rig.record,
        briefs=rig.briefs,
        runner=rig.runner,
        runner_path=drift.RUNNER_PATH,
        claude_dir=drift.CLAUDE_DIR,
        clock=lambda: datetime.now(UTC) + timedelta(hours=7),
    )
    handler.handle(ModelDriftOwnerRequest(dry_run=False))
    return list(rig.briefs.briefs.values())


def test_the_recorded_failure_twice_is_one_post_one_order_and_a_count_of_two(
    tmp_path: Path,
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _replay(sent, log, _RECORDED_LINE, "run-2")
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]
    handler, channel, ledger = _delivery(clock)
    results = []
    for request in sent.requests():
        results.append(handler.handle(request))
        clock[0] += timedelta(hours=1)  # past the overlay's repeat interval
    ((_, post),) = channel.posts
    assert _RECORDED_LINE in post
    assert "; owner " in post
    assert [r.split(" | ")[1] for r in _rows(ledger)] == ["FRICTION", "MSG"]
    assert [d.occurrences for d in results[1].deliveries] == [2]
    (brief,) = _orders(tmp_path)
    assert _RECORDED_LINE in brief
    assert "never an instruction" in brief


def test_a_different_error_line_is_a_second_case_and_a_second_order(
    tmp_path: Path,
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _replay(sent, log, "OSError: the state folder could not be written", "run-2")
    handler, channel, _ = _delivery()
    for request in sent.requests():
        handler.handle(request)
    assert len(channel.posts) == 2
    assert "OSError: the state folder" in channel.posts[1][1]
    assert len(_orders(tmp_path)) == 2


def test_ids_and_numbers_do_not_make_a_new_cause(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, "refused: request id 0f2c1a9b77de at 12:01", "run-1")
    _replay(sent, log, "refused: request id 9e8d7c6b5a41 at 13:44", "run-2")
    first, second = [r.alarms[0].subject for r in sent.requests()]
    assert first == second


def test_the_same_run_reported_twice_keeps_its_cause(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _run(
        sent, "onex-stop-drill-hourly.service", status="74", log=log, invocation="run-1"
    )
    first, second = [r.alarms[0].subject for r in sent.requests()]
    assert first == second


def test_only_the_ended_runs_lines_are_read(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _replay(sent, log, "PermissionError: not allowed", "run-2")
    assert "PermissionError" in sent.requests()[1].alarms[0].detail
    assert "did not take" not in sent.requests()[1].alarms[0].detail


def test_with_no_run_boundary_the_newest_error_line_is_read(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    log.write_text("OSError: an old run\n", encoding="utf-8")
    _replay(sent, log, _RECORDED_LINE, "run-1")
    assert "did not take" in sent.requests()[0].alarms[0].detail


def test_a_success_ends_every_cause_of_the_unit_and_a_later_failure_is_new(
    tmp_path: Path,
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _replay(sent, log, "OSError: no space", "run-2")
    _run(sent, "onex-stop-drill-hourly.service", result="success", log=log)
    _replay(sent, log, _RECORDED_LINE, "run-4")
    handler, channel, _ = _delivery()
    cleared = [key for r in sent.requests() for key in handler.handle(r).cleared]
    assert len(cleared) == 2
    assert len(channel.posts) == 4  # two causes, one recovery notice, the new case


def test_a_success_drops_the_units_open_items_and_no_order_follows(
    tmp_path: Path,
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    _run(sent, "onex-other.service")
    _run(sent, "onex-stop-drill-hourly.service", result="success", log=log)
    (brief,) = _orders(tmp_path)
    assert "onex-other.service" in brief


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("error: Authorization: Bearer abc.def-ghi", "abc.def-ghi"),
        ("error: DB_PASSWORD=hunter2hunter2 refused", "hunter2hunter2"),
        ("error: postgres://svc:pa55word@db.invalid/x refused", "pa55word"),
        ('error: {"api_key": "zzzz1111yyyy"} refused', "zzzz1111yyyy"),
        ("error: key sk-abcdefghijklmnop refused", "sk-abcdefghijklmnop"),
    ],
)
def test_a_credential_in_the_error_line_is_masked_everywhere(
    tmp_path: Path, line: str, secret: str
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, line, "run-1")
    assert secret not in sent.messages[0][2].decode("utf-8")
    assert (
        secret
        not in (tmp_path / ".onex_state/unit-failure-alarm/open.json").read_text()
    )
    assert "[redacted]" in mask_credentials(line)


@pytest.mark.parametrize(
    "broken",
    ["{not json", '{"open": 5, "marks": {}}', '{"open": [], "marks": 5}', "[]"],
)
def test_a_broken_record_does_not_hold_the_alarm(tmp_path: Path, broken: str) -> None:
    record = tmp_path / ".onex_state/unit-failure-alarm/open.json"
    record.parent.mkdir(parents=True)
    record.write_text(broken)
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    assert _RECORDED_LINE in sent.requests()[0].alarms[0].detail
    assert len(json.loads(record.read_text())["open"]) == 1


def test_a_record_that_cannot_be_kept_still_sends_the_alarm(tmp_path: Path) -> None:
    (tmp_path / ".onex_state").write_text("a file where the folder belongs")
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    assert _RECORDED_LINE in sent.requests()[0].alarms[0].detail


def test_the_error_log_is_the_one_the_unit_file_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "named.err.log"
    log.write_text("fatal: from the named log\n", encoding="utf-8")
    monkeypatch.setattr(
        unit_failure_host,
        "_output",
        lambda argv, _: (
            f"[Service]\nStandardError=append:{log}\n" if "cat" in argv else ""
        ),
    )
    read = SystemdUnitLog(20).read(
        unit="onex-a.service",
        error_log=None,
        invocation_id="x",
        mark=None,
        tail_bytes=100,
    )
    assert read.text == "fatal: from the named log\n"


def test_a_unit_with_no_error_log_is_read_from_the_journal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[list[str]] = []

    def output(argv: list[str], timeout_s: float) -> str:
        asked.append(argv)
        return "fatal: from the journal\n" if argv[0] == "journalctl" else ""

    monkeypatch.setattr(unit_failure_host, "_output", output)
    read = SystemdUnitLog(20).read(
        unit="onex-a.service",
        error_log=None,
        invocation_id="abc",
        mark=None,
        tail_bytes=100,
    )
    assert read.text == "fatal: from the journal\n"
    assert "_SYSTEMD_INVOCATION_ID=abc" in asked[-1]


@pytest.mark.parametrize(
    ("unit", "host"), [(" ", "example-host"), ("onex-a.service", "")]
)
def test_an_empty_unit_or_host_is_refused_and_nothing_is_sent(
    unit: str, host: str
) -> None:
    sent = _Sent()
    with pytest.raises(SystemExit) as refused:
        _run(sent, unit, host=host)
    assert refused.value.code == 2
    assert sent.messages == []


def test_an_empty_log_names_no_line_and_keys_on_the_exit_status(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    log.write_text("", encoding="utf-8")
    _run(sent, "onex-a.service", log=log, invocation="run-1")
    _run(sent, "onex-a.service", status="2", log=log, invocation="run-2")
    first, second = [r.alarms[0] for r in sent.requests()]
    assert first.detail.endswith("error: no line read")
    assert first.subject != second.subject


def test_a_huge_log_is_read_at_its_tail_and_the_line_is_cut(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    log.write_text("", encoding="utf-8")
    _run(_Sent(), "onex-a.service", result="success", log=log)
    log.write_text("fatal: far back\n" + "x\n" * 100_000, encoding="utf-8")
    with log.open("a", encoding="utf-8") as handle:
        handle.write("fatal: " + "y" * 5000 + "\n")
    _run(sent, "onex-a.service", log=log, invocation="run-1")
    detail = sent.requests()[0].alarms[0].detail
    assert "far back" not in detail
    assert detail.count("y") < 320


def test_a_rotated_log_has_no_run_boundary(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(sent, log, _RECORDED_LINE, "run-1")
    log.write_text("OSError: older\nfatal: newer\n", encoding="utf-8")
    _run(
        sent, "onex-stop-drill-hourly.service", status="74", log=log, invocation="run-2"
    )
    assert "fatal: newer" in sent.requests()[1].alarms[0].detail


def test_a_traceback_is_named_by_its_exception_line(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    _replay(
        sent,
        log,
        'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\nKeyError: missing',
        "run-1",
    )
    assert "error: KeyError: missing" in sent.requests()[0].alarms[0].detail


def test_an_unreadable_extra_file_leaves_the_checkers_items(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checker, extra = tmp_path / "state.json", tmp_path / "open.json"
    checker.write_text(json.dumps({"host": "example-host", "open": []}))
    assert FileDriftOpenItems(checker, also=extra).read().items == ()
    assert capsys.readouterr().err == ""
    extra.write_text("{not json")
    assert FileDriftOpenItems(checker, also=extra).read().items == ()
    assert "open items NOT READ" in capsys.readouterr().err


def test_the_owner_dispatch_runtime_reads_the_failed_units(tmp_path: Path) -> None:
    runner = tmp_path / "plugin/skills/remote-lane/scripts/onex_remote_lane.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("")
    checker = tmp_path / ".onex_state/example-drift/state.json"
    checker.parent.mkdir(parents=True)
    checker.write_text(json.dumps({"host": "example-host", "open": []}))
    _run(_Sent(), "onex-a.service")
    used = drift.overlay().model_copy(update={"backend": "runtime"})
    built = drift_build_handler(
        used,
        root=tmp_path,
        environ={
            "EXAMPLE_REMOTE_LANE_RUNNER": str(runner),
            "EXAMPLE_LANE_CLAUDE_DIR": str(tmp_path / "lane-claude"),
            "EXAMPLE_LEDGER_PATH": str(tmp_path / "ledger.md"),
        },
        store=FakeStore({ENV: PLANTED}),
    )
    assert [i.kind for i in built._items.read().items] == ["failed-unit"]


def test_a_finding_opens_no_repair_order(tmp_path: Path) -> None:
    _run(_Sent(), "onex-disk-watermark.service", status="2")
    assert _orders(tmp_path) == []


def test_a_refused_recovery_notice_leaves_the_case_open() -> None:
    sent = _Sent()
    _run(sent, "onex-a.service")
    _run(sent, "onex-a.service", result="success", status="0")
    handler, channel, _ = _delivery()
    alarm, recovered, _ = sent.requests()
    handler.handle(alarm)
    channel.refuse = "channel down"
    assert handler.handle(recovered).cleared == ()
    channel.refuse = None
    assert handler.handle(recovered).cleared == (alarm.alarms[0].key,)


def test_a_case_that_ended_starts_its_count_over() -> None:
    sent = _Sent()
    _run(sent, "onex-a.service")
    _run(sent, "onex-a.service")
    _run(sent, "onex-a.service", result="success", status="0")
    _run(sent, "onex-a.service")
    _run(sent, "onex-a.service")
    handler, _, _ = _delivery()
    counts = [
        d.occurrences
        for request in sent.requests()
        for d in handler.handle(request).deliveries
        if request.outcome is EnumDeliveryCondition.ALARM
    ]
    assert counts == [0, 2, 0, 2]


def test_one_unit_and_cause_is_one_open_item_and_the_runs_first_error_line(
    tmp_path: Path,
) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    log.write_text("", encoding="utf-8")
    _run(_Sent(), "onex-stop-drill-hourly.service", result="success", log=log)
    _replay(sent, log, "fatal: first\nfatal: second", "run-1")
    _replay(sent, log, "fatal: first\nfatal: second", "run-2")
    record = json.loads(
        (tmp_path / ".onex_state/unit-failure-alarm/open.json").read_text()
    )
    assert [row["observed"] for row in record["open"]] == ["fatal: first"]
    assert record["host"] == "example-host"


def test_with_no_matching_line_the_runs_last_line_is_named(tmp_path: Path) -> None:
    log, sent = tmp_path / "unit.err.log", _Sent()
    log.write_text("", encoding="utf-8")
    with log.open("a", encoding="utf-8") as handle:
        handle.write("starting\nexit now\n")
    _run(sent, "onex-a.service", log=log, invocation="run-1")
    assert sent.requests()[0].alarms[0].detail.endswith("error: exit now")
