# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repeat of one disk alarm carries the same request id and writes no second row (OMN-28171).

The recorded case: on 2026-12-30 an append was reported failed three times (two time limits, one failed exit) although
the rows had landed. Every run sent the fault under a new request id, so one fault has four rows on the ledger.

The ledger here answers as the real one does: the same id with the same rows is a duplicate, the same id with other
rows is refused.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    DiskFault,
    load_disk_alarm,
    raise_disk_alarms,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDiskAlarm,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelAppendOutcome,
    ProtocolReadingAppender,
)

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
GIB = 1024**3
MINUTES = 5 / 60


class _RunEnded(BaseException):
    """The unit manager ending the process inside the append."""


class _Ledger:
    """What landed, by request id, and what the caller is told about it."""

    def __init__(self) -> None:
        self.landed: dict[str, str] = {}
        self.sent: list[tuple[str, str]] = []
        self.answer = "accepted"
        self.lands = True
        self.ends_the_run = False

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.sent.append((request_id, rows))
        held = self.landed.get(request_id)
        if self.answer == "refused" or (held is not None and held != rows):
            return ModelAppendOutcome(status="refused", message="refused by the ledger")
        if self.lands:
            self.landed.setdefault(request_id, rows)
        if self.ends_the_run:
            raise _RunEnded
        if held is not None and self.answer == "accepted":
            return ModelAppendOutcome(status="duplicate", message=request_id)
        return ModelAppendOutcome(status=self.answer, message=request_id)

    @property
    def ids(self) -> set[str]:
        return {request_id for request_id, _ in self.sent}


class _Host:
    """One pool host with one 1000 GiB volume; a test moves the clock and the used space."""

    def __init__(self, home: Path, appender: ProtocolReadingAppender) -> None:
        self.home = home
        self.appender = appender
        self.at = START
        self.used = 870
        self.overlay = home / "overlay.yaml"
        self.overlay.write_text(
            yaml.safe_dump(
                {
                    "hosts": [
                        {
                            "name": "pool-a",
                            "scheduler": "systemd-user",
                            "reading_file": "$HOME/pool-a.json",
                            "admission_floor_gb": 10,
                            "volumes": [
                                {"path": "/", "warn_percent": 80, "page_percent": 85}
                            ],
                        }
                    ]
                }
            )
        )

    def tick(
        self, *, hours: float = 0, used: int | None = None
    ) -> tuple[ModelDiskAlarm, ...]:
        self.at += timedelta(hours=hours)
        self.used = self.used if used is None else used
        return (
            HandlerLabDiskWatermark(
                usage=lambda _p: Usage(
                    1000 * GIB, self.used * GIB, (1000 - self.used) * GIB
                ),
                now=lambda: self.at,
                home=self.home,
                inodes=lambda _p: InodeUsage(100, 90),
                inode_appender=self.appender,
                cleanup_units=lambda: (),
            )
            .handle(
                ModelLabDiskWatermarkRequest(
                    host_name="pool-a", overlay_file=str(self.overlay)
                )
            )
            .disk_alarms
        )


@pytest.mark.parametrize("answer", ["error", "pending"])
def test_a_row_that_landed_and_was_reported_failed_is_not_written_again(
    tmp_path: Path, answer: str
) -> None:
    ledger = _Ledger()
    ledger.answer = answer
    host = _Host(tmp_path, ledger)
    (first,) = host.tick()
    assert not first.written
    host.tick(hours=MINUTES, used=871)  # other figures: a new row would differ
    ledger.answer = "accepted"
    (third,) = host.tick(hours=MINUTES, used=872)
    assert third.written
    assert third.row == first.row
    assert len(ledger.ids) == 1
    assert len(ledger.landed) == 1
    host.tick(hours=MINUTES)
    assert len(ledger.sent) == 3  # confirmed: nothing more is sent


def test_a_row_that_never_left_is_written_once_when_the_route_returns(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    ledger.answer, ledger.lands = "error", False
    host = _Host(tmp_path, ledger)
    (first,) = host.tick()
    for _ in range(
        3
    ):  # down for longer than the quiet hours, the fault present throughout
        host.tick(hours=10, used=900)
    ledger.answer, ledger.lands = "accepted", True
    (again,) = host.tick(hours=10)
    assert again.written
    assert list(ledger.landed.values()) == [first.row + "\n"]
    assert len(ledger.ids) == 1


def test_a_run_ended_inside_the_append_leaves_its_id_to_the_next(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    ledger.ends_the_run = True
    host = _Host(tmp_path, ledger)
    with pytest.raises(_RunEnded):
        host.tick()
    ledger.ends_the_run = False
    (again,) = host.tick(hours=MINUTES, used=871)
    assert again.written
    assert len(ledger.ids) == 1
    assert len(ledger.landed) == 1


def test_a_refused_row_is_built_again_from_the_next_reading(tmp_path: Path) -> None:
    ledger = _Ledger()
    ledger.answer = "refused"
    host = _Host(tmp_path, ledger)
    (first,) = host.tick()
    assert first.note.startswith("append refused")
    ledger.answer = "accepted"
    (again,) = host.tick(hours=MINUTES, used=871)
    assert again.written
    assert "87.1% used" in again.row
    assert len(ledger.ids) == 2
    assert len(ledger.landed) == 1


def test_a_fault_that_leaves_and_returns_within_the_quiet_hours_keeps_its_id(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    ledger.answer = "error"
    host = _Host(tmp_path, ledger)
    host.tick()
    assert host.tick(hours=MINUTES, used=800) == ()
    ledger.answer = "accepted"
    (back,) = host.tick(hours=1, used=870)
    assert back.written
    assert len(ledger.ids) == 1
    assert len(ledger.landed) == 1


def test_a_fault_that_is_over_for_the_quiet_hours_is_a_new_alarm(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    ledger.answer = "error"
    host = _Host(tmp_path, ledger)
    host.tick()
    host.tick(hours=30, used=700)
    ledger.answer = "accepted"
    (new,) = host.tick(hours=1, used=870)
    assert new.written
    assert len(ledger.ids) == 2


def _raise(
    ledger: _Ledger, state_file: Path, faults: list[DiskFault]
) -> tuple[ModelDiskAlarm, ...]:
    return raise_disk_alarms(
        "pool-a",
        faults,
        load_disk_alarm(),
        now=START,
        # Read off the module, so that on a base without it the other tests still run and show the second row.
        send=partial(
            handler_lab_disk_watermark.send_disk_alarm_row,
            ledger,
            load_disk_alarm().quiet_hours,
        ),
        state_file=state_file,
        persist=True,
    )


@pytest.mark.parametrize(
    "kept",
    [
        "",
        "{cut",
        "[1]",
        '{"mark:/": {"request_id": "", "row": "r", "tried_at": "2026-12-30T12:00:00Z"}}',
        '{"mark:/": {"request_id": "i", "row": "", "tried_at": "2026-12-30T12:00:00Z"}}',
        '{"mark:/": {"request_id": "i", "row": "r", "tried_at": "2026-12-30T12:00:00"}}',
    ],
)
def test_a_kept_row_that_cannot_be_read_is_built_again(
    tmp_path: Path, kept: str
) -> None:
    (tmp_path / "state.json.unconfirmed.json").write_text(kept)
    ledger = _Ledger()
    (alarm,) = _raise(ledger, tmp_path / "state.json", [DiskFault("mark:/", "full")])
    assert alarm.written
    ((request_id, rows),) = ledger.sent
    assert request_id != "i"
    assert rows.endswith("| full\n")


@pytest.mark.parametrize("answer", ["accepted", "duplicate", "refused"])
def test_no_row_stays_kept_once_the_ledger_has_answered(
    tmp_path: Path, answer: str
) -> None:
    ledger = _Ledger()
    ledger.answer = answer
    _raise(ledger, tmp_path / "state.json", [DiskFault("mark:/", "full")])
    assert json.loads((tmp_path / "state.json.unconfirmed.json").read_text()) == {}


def test_each_fault_has_its_own_id_and_one_fault_named_twice_has_one(
    tmp_path: Path,
) -> None:
    ledger = _Ledger()
    ledger.answer = "error"
    full = DiskFault("mark:/", "full")
    _raise(
        ledger,
        tmp_path / "state.json",
        [full, DiskFault("cleanup:a.service", "dead"), full],
    )
    first, other, twice = (request_id for request_id, _ in ledger.sent)
    assert first == twice != other
    assert len(ledger.landed) == 2


def test_a_state_file_that_cannot_be_written_does_not_keep_the_row_off_the_ledger(
    tmp_path: Path,
) -> None:
    (tmp_path / "volume").write_text("a file where the state folder should be")
    ledger = _Ledger()
    with pytest.raises(FileExistsError):
        _raise(ledger, tmp_path / "volume" / "state.json", [DiskFault("k", "full")])
    assert len(ledger.landed) == 1


def test_the_append_command_cut_at_its_time_limit_gets_the_same_id_again(
    tmp_path: Path,
) -> None:
    """The real appender against a command that keeps the rows and then answers too late."""
    command = tmp_path / "append.py"
    command.write_text(
        "import json, pathlib, sys, time\n"
        "box = pathlib.Path(sys.argv[1])\n"
        "request_id = sys.argv[sys.argv.index('--request-id') + 1]\n"
        "rows, kept = sys.stdin.read(), box / request_id\n"
        "if kept.exists():\n"
        "    status = 'duplicate' if kept.read_text() == rows else 'error'\n"
        "    print(json.dumps({'status': status}))\n"
        "else:\n"
        "    kept.write_text(rows)\n"
        "    time.sleep(60)\n"
    )
    box = tmp_path / "ledger"
    box.mkdir()
    host = _Host(
        tmp_path,
        CommandLedgerAppender(
            [sys.executable, str(command), str(box)], "lane", "pool-a", 5
        ),
    )
    (first,) = host.tick()
    assert first.note == "append error: append-command-failed:TimeoutExpired"
    (again,) = host.tick(hours=MINUTES, used=871)
    assert again.written, again.note
    assert len(list(box.iterdir())) == 1
