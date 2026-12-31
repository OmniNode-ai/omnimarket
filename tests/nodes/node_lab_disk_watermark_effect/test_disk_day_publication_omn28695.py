# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One judged disk day is one ledger row, also when the answer of a try is lost (OMN-28695).

The watermark handler runs on frozen host readings. Its real appender starts the real ``work-ledger append`` command (in
process), the command uses the real outbox, and the ledger host behind the bus is the real append handler on the database
mode over an in-memory store. Only the bus, the process boundary and the loss of an answer are stood in for.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.handlers import ledger_append_via_node
from omnimarket.handlers.bus_binding import outbox
from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    disk_day,
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_disk_day import (
    ModelDiskDay,
    ModelDiskDays,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_private_hosted_minutes_watch_effect.handlers.handler_private_hosted_minutes_watch import (
    append_ledger,
)
from omnimarket.nodes.node_prove_running_workflow import runtime_prove_running
from omnimarket.nodes.node_reading_writer_effect.adapters import ledger_adapters
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelFileLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelLedgerQuery
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.alarm_io import (
    BusAlarmLedger,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import LocalLedgerFile
from omnimarket.work_ledger_bus import cli as bus_cli
from tests.unit.bus_binding.test_bus_binding_fallback import LANE, _Switch
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit

DAY = "2026-12-22"
NOW = datetime(2026, 12, 23, 0, 13, 21, tzinfo=UTC)
GOOD = ModelDiskDay(readings=288)
BAD = ModelDiskDay(readings=1)
PRINCIPAL = "principal"
GIB = 1024**3


class _LedgerHost:
    """The serve behind the bus: the real append handler on the database mode."""

    def __init__(self, root: Path) -> None:
        self.store = InMemoryBusLedgerStore()
        ledger = root / "ledger.md"
        ledger.write_text("", encoding="utf-8")
        self.handler = HandlerWorkLedgerAppendEffect(
            None,
            LocalLedgerFile(ledger),
            "ledger-host",
            writer_principals=(PRINCIPAL, "other"),
            fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        )
        self.handler.bind_bus(self.store, InMemoryBusLedgerJudge())
        self.sent: list[ModelWorkLedgerAppendRequest] = []
        self.receipts: list[ModelWorkLedgerAppendReceipt] = []
        #: The serve takes the command and its answer never reaches the publisher.
        self.silent = False
        #: The broker login the serve reads from the writer's topic.
        self.principal = PRINCIPAL

    def caller(self, bus: object, *, principal: str) -> _LedgerHost:
        del bus, principal
        return self

    def take(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt:
        self.sent.append(request)
        receipt = self.handler.handle(request, writer_principal=self.principal)
        self.receipts.append(receipt)
        return receipt

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt:
        del timeout_s
        receipt = self.take(request)
        if self.silent:
            raise TimeoutError
        return receipt

    async def stop(self) -> None:
        return None


class _Route:
    """The process boundary between the disk check and the append command."""

    def __init__(self) -> None:
        #: How many coming commands finish and still lose their answer to the caller.
        self.lose = 0
        #: Run once, after the command finished and before the caller sees its answer.
        self.meanwhile: Callable[[], None] | None = None

    def run(
        self, argv: Sequence[str], *, input: str, **_: object
    ) -> subprocess.CompletedProcess[str]:
        args = list(argv)[list(argv).index("append") :]
        done = CliRunner().invoke(bus_cli.work_ledger_group, args, input=input)
        if self.meanwhile is not None:
            other, self.meanwhile = self.meanwhile, None
            other()
        if self.lose:
            self.lose -= 1
            raise subprocess.TimeoutExpired(args, 1)
        return subprocess.CompletedProcess(args, done.exit_code, done.stdout, "")


class _Channel:
    def __init__(self) -> None:
        self.posts: list[str] = []
        self.delivered = True

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        assert category == "host-disk"
        self.posts.append(text)
        if not self.delivered:
            return ModelAlarmSendReceipt(delivered=False, failure="timed_out")
        return ModelAlarmSendReceipt(delivered=True, message_ref="1.2")


class _Lab:
    def __init__(
        self,
        root: Path,
        workspace: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.root, self.workspace, self.monkeypatch = root, workspace, monkeypatch
        self.host = _LedgerHost(root)
        self.route = _Route()
        self.switch = _Switch()
        self.switch.up = True
        monkeypatch.setattr(bus_cli, "open_lab_run_bus", self.switch)
        monkeypatch.setattr(bus_cli, "bound_lane_principal", lambda: PRINCIPAL)
        monkeypatch.setattr(bus_cli, "WorkLedgerAppendCaller", self.host.caller)
        monkeypatch.setattr(
            ledger_adapters,
            "subprocess",
            SimpleNamespace(
                run=self.route.run, TimeoutExpired=subprocess.TimeoutExpired
            ),
        )
        monkeypatch.setenv(
            "ONEX_LEDGER_BUS_APPEND_COMMAND",
            f"python -m omnimarket.work_ledger_bus.cli append --bus-lane {LANE}"
            f" --omnibase-path {workspace}",
        )

    def judge(self, name: str = "judge", noted: ModelDiskDay = GOOD) -> _Judge:
        return _Judge(self, self.root / name, noted)

    def rows(self) -> int:
        return self.host.store.head

    def command_requests(self) -> list[uuid.UUID]:
        return [request.request_id for request in self.host.sent]


class _Judge:
    """The judging host: its overlay row, its day file, its verdict memory and its outbox."""

    def __init__(self, lab: _Lab, home: Path, noted: ModelDiskDay) -> None:
        self.lab, self.home = lab, home
        self.channel = _Channel()
        home.mkdir(parents=True)
        self.overlay = home / "overlay.yaml"
        row = {
            "name": "pool-a",
            "scheduler": "systemd-user",
            "reading_file": "$HOME/pool-a.json",
            "admission_floor_gb": 10,
            "volumes": [{"path": "/", "warn_percent": 80, "page_percent": 85}],
            "day_verdict": {
                "hosts": ["pool-a"],
                "read_command": ["cat", "{file}"],
                "timeout_seconds": 5,
                "ticket": "OMN-28174",
            },
        }
        self.overlay.write_text(yaml.safe_dump({"hosts": [row]}), encoding="utf-8")
        self.reading_file = home / "pool-a.json"
        self.verdicts = home / "pool-a.json.day-verdicts.json"
        self.note(noted)

    def note(self, noted: ModelDiskDay, day: str = DAY) -> None:
        kept = ModelDiskDays(days={day: noted})
        disk_day.day_file(self.reading_file).write_text(
            kept.model_dump_json(), encoding="utf-8"
        )

    def run(self, at: datetime = NOW) -> None:
        self.lab.monkeypatch.setenv("ONEX_STATE_DIR", str(self.home / "state"))
        HandlerLabDiskWatermark(
            usage=lambda _p: Usage(1000 * GIB, 100 * GIB, 900 * GIB),
            now=lambda: at,
            home=self.home,
            inodes=lambda _p: InodeUsage(100, 90),
            open_channel=lambda _timeout: self.channel,
            cleanup_units=lambda: (),
            mounts=lambda: "",
        ).handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(self.overlay)
            )
        )

    def remembered(self) -> dict[str, bool]:
        if not self.verdicts.exists():
            return {}
        return dict(json.loads(self.verdicts.read_text(encoding="utf-8")))


@pytest.fixture
def lab(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> _Lab:
    return _Lab(tmp_path, workspace, monkeypatch)


def _tries(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("disk-day try ")
    ]


def _unknown(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("disk-day notice delivery unknown ")
    ]


# --------------------------------------------------------------------------- one row for one day


@pytest.mark.parametrize("later", [299, 600])
def test_disk_day_stored_once_when_the_first_answer_is_lost(
    lab: _Lab, later: int
) -> None:
    judge = lab.judge()
    lab.route.lose = 1

    judge.run()
    # The command got its answer and settled it; only the disk check did not hear it.
    assert lab.rows() == 1
    assert judge.remembered() == {}
    attempts = judge.home / "state" / outbox.OUTBOX_DIRNAME / outbox.ATTEMPTS_DIRNAME
    assert list(attempts.glob("*.json")) == []

    judge.run(NOW + timedelta(seconds=later))
    judge.run(NOW + timedelta(seconds=later + 300))

    assert lab.rows() == 1, "the judged day was stored twice"
    first, second = lab.command_requests()
    assert first == second
    assert [r.status.value for r in lab.host.receipts] == ["accepted", "duplicate"]
    assert lab.host.receipts[1].ledger_seq == 1
    assert lab.host.sent[0].rows == lab.host.sent[1].rows
    assert lab.host.sent[1].rows.startswith("2026-12-23T00:10:00Z | STATUS | ")
    assert judge.remembered() == {DAY: True}


def test_disk_day_stored_once_when_a_second_judge_runs_meanwhile(lab: _Lab) -> None:
    first, second = lab.judge("first"), lab.judge("second")
    lab.route.meanwhile = lambda: second.run(NOW + timedelta(seconds=1))

    first.run()

    assert lab.rows() == 1
    assert [r.status.value for r in lab.host.receipts] == ["accepted", "duplicate"]
    assert first.remembered() == second.remembered() == {DAY: True}


def test_disk_day_stored_once_when_the_verdict_memory_is_lost(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge(noted=BAD)
    judge.run()
    judge.verdicts.unlink()

    judge.run(NOW + timedelta(minutes=5))

    assert lab.rows() == 1
    assert [r.status.value for r in lab.host.receipts] == ["accepted", "duplicate"]
    assert len(judge.channel.posts) == 1
    assert len(_unknown(caplog)) == 1


@pytest.mark.parametrize(
    "change", ["streak", "evidence", "principal"], ids=lambda value: value
)
def test_disk_day_stored_once_and_a_changed_block_is_refused(
    lab: _Lab, change: str, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge()
    if change == "streak":
        judge.verdicts.write_text('{"2026-12-21": true}', encoding="utf-8")
    lab.route.lose = 1
    judge.run()
    stored = lab.host.sent[0].rows
    if change == "streak":
        judge.verdicts.unlink()
    elif change == "evidence":
        judge.note(BAD)
    else:
        lab.host.principal = "other"

    judge.run(NOW + timedelta(minutes=5))

    assert lab.rows() == 1
    assert lab.host.receipts[-1].status.value == "refused"
    assert lab.host.receipts[-1].exit_code == 65
    assert DAY not in judge.remembered()
    assert judge.channel.posts == []
    assert lab.host.sent[0].rows == stored
    assert "outcome=refused" in _tries(caplog)[-1]


def test_disk_day_stored_once_per_day_and_not_before_it_is_settled(lab: _Lab) -> None:
    judge = lab.judge()

    judge.run(NOW.replace(minute=9, second=59))
    assert lab.host.sent == []
    judge.run(NOW.replace(minute=10, second=0))
    judge.note(GOOD, "2026-12-23")
    judge.run(NOW + timedelta(days=1))

    assert lab.rows() == 2
    first, second = lab.command_requests()
    assert first != second


def test_disk_day_stored_once_under_an_id_of_scope_lane_ticket_and_day(
    lab: _Lab,
) -> None:
    lab.judge("red", noted=BAD).run()

    namespace = uuid.uuid5(uuid.NAMESPACE_URL, "onex:omnimarket:lab-disk-day")
    words = [
        f"bus-lane={LANE} omnibase-path={lab.workspace}",
        "lab-disk-watermark",
        "OMN-28174",
        "disk-day",
        DAY,
    ]
    assert lab.command_requests() == [_version_8(namespace, json.dumps(words))]


def test_disk_day_stored_once_and_a_changed_settlement_is_refused(lab: _Lab) -> None:
    judge = lab.judge()
    lab.route.lose = 1
    judge.run()
    rules = disk_day.load_rules().model_copy(update={"settle_minutes": 12})
    lab.monkeypatch.setattr(
        "omnimarket.nodes.node_lab_disk_watermark_effect.handlers."
        "handler_lab_disk_watermark.load_rules",
        lambda: rules,
    )

    judge.run(NOW + timedelta(minutes=5))

    first, second = lab.command_requests()
    assert first == second
    assert lab.host.sent[1].rows.startswith("2026-12-23T00:12:00Z | ")
    assert lab.host.receipts[1].status.value == "refused"
    assert lab.rows() == 1


# --------------------------------------------------------------------------- the journal line and the notice


def test_disk_day_try_is_logged_and_only_an_accepted_row_posts(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    judge = lab.judge(noted=BAD)
    lab.route.lose = 1

    judge.run()
    judge.run(NOW + timedelta(minutes=5))

    (asked, _) = lab.command_requests()
    lost, repeated = _tries(caplog)
    assert f"day={DAY} asked={asked} answered=None reused=None raw=None" in lost
    assert "seq=None outcome=error" in lost
    assert f"day={DAY} asked={asked} answered={asked} reused=None" in repeated
    assert "raw=duplicate seq=1 outcome=duplicate" in repeated
    assert judge.channel.posts == []
    assert len(_unknown(caplog)) == 1


@pytest.mark.parametrize(
    ("silent", "raw"), [(True, "raw=pending"), (False, "raw=None")]
)
def test_disk_day_try_is_logged_with_a_pending_answer_apart_from_none(
    lab: _Lab, caplog: pytest.LogCaptureFixture, silent: bool, raw: str
) -> None:
    judge = lab.judge(noted=BAD)
    lab.host.silent = silent
    lab.route.lose = 0 if silent else 1

    judge.run()

    assert raw in _tries(caplog)[0]
    assert judge.remembered() == {}
    assert judge.channel.posts == []


def test_disk_day_try_is_logged_and_an_accepted_red_day_posts_once(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge(noted=BAD)

    judge.run()
    judge.run(NOW + timedelta(minutes=5))

    assert len(_tries(caplog)) == 1
    assert "raw=accepted seq=1 outcome=accepted" in _tries(caplog)[0]
    assert len(judge.channel.posts) == 1
    assert _unknown(caplog) == []


def test_disk_day_try_is_logged_and_the_seventh_green_day_posts(lab: _Lab) -> None:
    judge = lab.judge()
    six = {f"2026-12-{day}": True for day in range(16, 22)}
    judge.verdicts.write_text(json.dumps(six), encoding="utf-8")

    judge.run()

    (post,) = judge.channel.posts
    assert "7 days in a row" in post


def test_disk_day_try_is_logged_when_a_notice_has_no_delivery_receipt(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge(noted=BAD)
    judge.channel.delivered = False

    judge.run()
    judge.run(NOW + timedelta(minutes=5))

    assert len(judge.channel.posts) == 1
    assert len(_unknown(caplog)) == 1


# --------------------------------------------------------------------------- a fixed id through the outbox


def _row(request_id: uuid.UUID, words: str = "words", lane: str = "lane-a") -> str:
    return (
        f"2026-12-23T00:10:00Z | STATUS | lane={lane} | ticket=OMN-28695 | {words}"
        f" | req={request_id}"
    )


def _request(
    request_id: uuid.UUID, words: str = "words", *, lane: str = "lane-a", at: int = 0
) -> ModelWorkLedgerAppendRequest:
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=_row(request_id, words, lane),
        requested_by_lane=lane,
        requesting_host="pool-a",
        requested_at=NOW + timedelta(seconds=at),
    )


def _version_8(namespace: uuid.UUID, key: str) -> uuid.UUID:
    """The id a key gets when it is marked to be sent as asked: its derived id, carrying version 8."""
    derived = uuid.uuid5(namespace, key)
    return uuid.UUID(int=derived.int & ~(0xF << 76) | (8 << 76))


def _fixed(name: str) -> uuid.UUID:
    return _version_8(uuid.NAMESPACE_URL, name)


def _command(lab: _Lab, request_id: uuid.UUID, words: str = "words") -> str:
    lab.monkeypatch.setenv("ONEX_STATE_DIR", str(lab.root / "state"))
    done = CliRunner().invoke(
        bus_cli.work_ledger_group,
        [
            "append",
            "--bus-lane",
            LANE,
            "--omnibase-path",
            str(lab.workspace),
            "--lane",
            "lane-a",
            "--host",
            "pool-a",
            "--request-id",
            str(request_id),
        ],
        input=_row(request_id, words),
    )
    return done.stdout


@pytest.mark.parametrize("lane", ["lane-a", "lab-disk-watermark"])
def test_fixed_request_id_is_sent_as_asked_and_leaves_no_attempt(
    tmp_path: Path, lane: str
) -> None:
    request = _request(_fixed("one"), lane=lane)

    assert outbox.first_attempt(tmp_path / "state", request) == request
    assert not (tmp_path / "state").exists()


def test_fixed_request_id_is_sent_as_asked_with_the_same_id_and_other_rows(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    first = _request(_fixed("one"), "first words")
    second = _request(_fixed("one"), "second words")

    assert outbox.first_attempt(state, first) == first
    assert outbox.first_attempt(state, second) == second


def test_fixed_request_id_is_sent_as_asked_beside_an_outstanding_random_one(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    random = _request(uuid.uuid4())
    assert outbox.first_attempt(state, random) == random

    fixed = _request(_fixed("one"))
    assert outbox.first_attempt(state, fixed) == fixed
    assert outbox.first_attempt(state, _request(uuid.uuid4(), at=30)) == random


def test_fixed_request_id_is_sent_as_asked_when_the_disk_day_made_it(
    tmp_path: Path,
) -> None:
    made, _stamp = handler_lab_disk_watermark.disk_day_identity(
        "scope", "lane-a", "OMN-28174", DAY, 10
    )
    request = _request(uuid.UUID(made))

    assert outbox.first_attempt(tmp_path / "state", request) == request
    assert not (tmp_path / "state").exists(), "the day's id was recorded as an attempt"


def test_fixed_request_id_is_sent_as_asked_through_the_command(lab: _Lab) -> None:
    lab.host.silent = True
    old = uuid.uuid4()
    _command(lab, old)
    lab.host.silent = False

    _command(lab, _fixed("scope-one"))
    lab.host.silent = True
    _command(lab, _fixed("scope-two"))
    lab.host.silent = False
    _command(lab, _fixed("scope-two"))

    assert lab.command_requests() == [
        old,
        _fixed("scope-one"),
        _fixed("scope-two"),
        _fixed("scope-two"),
    ]


def test_fixed_request_id_is_sent_as_asked_into_the_degraded_queue(lab: _Lab) -> None:
    lab.host.silent = True
    _command(lab, uuid.uuid4())
    lab.switch.up = False

    printed = _command(lab, _fixed("one"))

    assert json.loads(printed)["status"] == "spooled"
    ((_, queued),) = outbox.pending(lab.root / "state")
    assert queued.request_id == _fixed("one")
    assert queued.rows.strip() == _row(_fixed("one"))


# --------------------------------------------------------------------------- every other caller, unchanged


@pytest.mark.parametrize(
    "derived",
    [uuid.uuid4(), uuid.uuid5(uuid.NAMESPACE_URL, "derived")],
    ids=["random", "version-5"],
)
def test_other_request_ids_are_retried_as_before(
    tmp_path: Path, derived: uuid.UUID
) -> None:
    state = tmp_path / "state"
    first = _request(derived)

    assert outbox.first_attempt(state, first) == first
    assert outbox.first_attempt(state, _request(derived, at=300)) == first


def _through_the_route(lab: _Lab, module: object) -> None:
    lab.monkeypatch.setattr(
        module,
        "subprocess",
        SimpleNamespace(run=lab.route.run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    lab.monkeypatch.setenv("ONEX_STATE_DIR", str(lab.root / "state"))


def _lost(lab: _Lab, how: str) -> None:
    """The first try's answer is lost: before the publisher hears it, or after it settled its attempt."""
    lab.host.silent = how == "publisher"
    lab.route.lose = int(how == "caller")


def _stamped(minute: int, lane: str) -> str:
    return f"2026-12-23T00:{minute:02d}:00Z | STATUS | lane={lane} | ticket=OMN-28695 | words"


def test_other_request_ids_keep_one_row_for_the_prove_running_step(lab: _Lab) -> None:
    _through_the_route(lab, ledger_adapters)
    lab.monkeypatch.setenv(
        runtime_prove_running.BUS_APPEND_COMMAND_ENV,
        f"python -m omnimarket.work_ledger_bus.cli append --bus-lane {LANE}"
        f" --omnibase-path {lab.workspace}",
    )
    lab.monkeypatch.setenv(runtime_prove_running.HOST_NAME_ENV, "pool-a")

    def step(minute: int) -> tuple[int, str]:
        request_id = uuid.uuid5(uuid.NAMESPACE_URL, "onex:prove-running:step")
        row = f"{_stamped(minute, 'lane-a')} | req={request_id}"
        return runtime_prove_running._append_row(row, "step", "lane-a")

    _lost(lab, "publisher")
    assert step(10)[0] == 1
    _lost(lab, "none")

    assert step(15) == (0, ""), "the retried write-row step was refused"
    assert lab.rows() == 1


def test_other_request_ids_keep_one_row_for_the_alarm_ledger(lab: _Lab) -> None:
    _through_the_route(lab, ledger_append_via_node)
    _lost(lab, "publisher")
    assert BusAlarmLedger().append(_stamped(10, "silent-failure-alarm"))[0] is False
    _lost(lab, "none")

    ok, detail = BusAlarmLedger().append(_stamped(15, "silent-failure-alarm"))

    assert ok, detail
    assert lab.rows() == 1, "the same words were stored twice"


def test_other_request_ids_keep_the_second_minutes_watch_run(lab: _Lab) -> None:
    _through_the_route(lab, ledger_append_via_node)
    day = date(2026, 12, 22)
    _lost(lab, "publisher")
    assert append_ledger(_stamped(10, "private-hosted-minutes-watch"), day)[0] is False
    _lost(lab, "none")

    ok, detail = append_ledger(_stamped(15, "private-hosted-minutes-watch"), day)

    assert ok, detail
    assert lab.rows() == 1


# --------------------------------------------------------------------------- the recorded week

#: Tries per judged day on the judging host, 22 to 27 December: eleven stored rows for six days. The times of the days
#: with one row, and of the first retried day of 26 December, are nominal; 23 and 27 December are as read.
_WEEK: dict[str, tuple[str, ...]] = {
    "2026-12-22": ("00:10:00",),
    "2026-12-23": ("00:10:58", "00:16:00", "00:21:00", "00:30:59"),
    "2026-12-24": ("00:10:00",),
    "2026-12-25": ("00:10:00",),
    "2026-12-26": ("00:12:00", "00:22:00"),
    "2026-12-27": ("00:12:34", "00:22:34"),
}


def test_disk_day_stored_once_for_each_day_of_the_recorded_week(lab: _Lab) -> None:
    judge = lab.judge()

    for day, tries in _WEEK.items():
        judge.note(GOOD, day)
        for index, clock in enumerate(tries):
            lab.route.lose = int(index < len(tries) - 1)
            at = datetime.strptime(f"{day} {clock} +0000", "%Y-%m-%d %H:%M:%S %z")
            judge.run(at + timedelta(days=1))

    statuses = [receipt.status.value for receipt in lab.host.receipts]
    assert (lab.rows(), statuses.count("accepted"), statuses.count("duplicate")) == (
        6,
        6,
        5,
    )


# --------------------------------------------------------------------------- the guards and the receipt


def test_disk_day_try_is_logged_only_with_an_append_command(lab: _Lab) -> None:
    judge = lab.judge(noted=BAD)
    lab.monkeypatch.delenv("ONEX_LEDGER_BUS_APPEND_COMMAND")
    failure = ""

    try:
        judge.run()
    except Exception as exc:
        failure = repr(exc)

    assert failure == "", "a host with no append command failed its run"
    assert lab.command_requests() == []
    assert judge.remembered() == {}


def test_disk_day_try_is_logged_and_no_channel_is_not_an_unknown_delivery(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge(noted=BAD)
    judge.channel = None

    judge.run()

    assert lab.rows() == 1
    assert _unknown(caplog) == [], "a host with no channel reported a lost notice"


@pytest.mark.parametrize("code", [0, 1, 65, 70, 75])
def test_disk_day_try_is_logged_with_what_the_command_printed_at_every_exit(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    printed = '{"status": "refused", "message": "printed beside the exit"}\n'
    monkeypatch.setattr(
        ledger_adapters,
        "subprocess",
        SimpleNamespace(
            run=lambda argv, **_: subprocess.CompletedProcess(argv, code, printed, ""),
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )

    outcome = ledger_adapters.CommandLedgerAppender(
        ["append"], "lane-a", "pool-a", 5
    ).append("row\n", str(uuid.uuid4()))

    assert outcome.receipt == printed, f"the printed receipt was dropped at exit {code}"


def test_disk_day_file_source_reads_the_archive_folder_beside_the_ledger(
    tmp_path: Path,
) -> None:
    live = tmp_path / "ledger.md"
    live.write_text("", encoding="utf-8")
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "roll.md").write_text(
        "2026-12-23T00:10:00Z | STATUS | lane=lane-a | ticket=OMN-28695 | rolled\n",
        encoding="utf-8",
    )
    source = ledger_adapters.build_row_source(
        ModelFileLedgerReadRoute(
            route="file",
            path_env="LEDGER",
            archive_subdir="archive",
            timeout_seconds=5,
            row_limit=100,
        ),
        {"LEDGER": str(live)},
    )

    read = source.read(
        ModelLedgerQuery(
            row_type="STATUS",
            since=datetime(2026, 12, 22, tzinfo=UTC),
            until=datetime(2026, 12, 24, tzinfo=UTC),
        )
    )

    assert "rolled" in str(read), "the roll in the archive folder was not read"


# --------------------------------------------------------------------------- the degraded queue, unchanged


def _drain(lab: _Lab, state: Path, *, lose: bool = False) -> outbox.DrainResult:
    async def send(
        request: ModelWorkLedgerAppendRequest,
    ) -> ModelWorkLedgerAppendReceipt:
        receipt = lab.host.take(request)
        if lose:
            raise TimeoutError
        return receipt

    return asyncio.run(outbox.drain(state, send))


def test_disk_day_stored_once_after_a_spooled_try(
    lab: _Lab, caplog: pytest.LogCaptureFixture
) -> None:
    judge = lab.judge(noted=BAD)
    lab.switch.up = False

    judge.run()

    assert "raw=spooled seq=None outcome=error" in _tries(caplog)[0]
    assert judge.remembered() == {}
    assert judge.channel.posts == []

    lab.switch.up = True
    judge.run(NOW + timedelta(minutes=5))

    assert lab.rows() == 1
    assert "outcome=duplicate" in _tries(caplog)[1]
    assert judge.remembered() == {DAY: False}


def test_disk_day_stored_once_when_a_queued_row_lands_the_next_day(lab: _Lab) -> None:
    judge = lab.judge()
    lab.switch.up = False
    judge.run()

    result = _drain(lab, judge.home / "state")

    assert (result.replayed, result.remaining) == (1, 0)
    assert lab.rows() == 1


@pytest.mark.parametrize(
    ("other_words", "duplicates", "refused"), [("words", 1, 0), ("other", 0, 1)]
)
def test_disk_day_stored_once_from_two_queued_files_of_one_id(
    lab: _Lab, tmp_path: Path, other_words: str, duplicates: int, refused: int
) -> None:
    state = tmp_path / "state"
    queued = outbox.queue_request(state, _request(_fixed("one")))
    other = outbox.queue_request(
        tmp_path / "other", _request(_fixed("one"), other_words)
    )
    other.rename(queued.parent / other.name)

    result = _drain(lab, state)

    assert (result.replayed, result.duplicates, result.refused) == (
        1,
        duplicates,
        refused,
    )
    assert lab.rows() == 1


def test_disk_day_stored_once_when_a_drain_loses_its_receipt(
    lab: _Lab, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    queued = outbox.queue_request(state, _request(_fixed("one")))

    assert _drain(lab, state, lose=True).remaining == 1
    assert queued.exists()
    result = _drain(lab, state)

    assert (result.duplicates, result.remaining) == (1, 0)
    assert lab.host.receipts[-1].ledger_seq == 1
    assert lab.rows() == 1


def test_disk_day_stored_once_when_the_changed_block_arrives_first(
    lab: _Lab, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    outbox.queue_request(state, _request(_fixed("one")))
    assert lab.host.take(_request(_fixed("one"), "changed")).status.value == "accepted"

    result = _drain(lab, state)

    assert (result.refused, result.remaining) == (1, 0)
    assert list((outbox.outbox_dir(state) / outbox.REFUSED_DIRNAME).glob("*.json"))
    assert lab.rows() == 1


def test_disk_day_stored_once_beside_a_corrupt_queue_file(lab: _Lab) -> None:
    judge = lab.judge()
    lab.switch.up = False
    judge.run()
    ((path, _),) = outbox.pending(judge.home / "state")
    path.write_text("{", encoding="utf-8")

    judge.run(NOW + timedelta(minutes=5))

    assert path.read_text(encoding="utf-8") == "{"
    assert outbox.pending_count(judge.home / "state") == 0
    lab.switch.up = True
    judge.run(NOW + timedelta(minutes=10))
    assert lab.rows() == 1
    assert judge.remembered() == {DAY: True}
    assert path.read_text(encoding="utf-8") == "{"
