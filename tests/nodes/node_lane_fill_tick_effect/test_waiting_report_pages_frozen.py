# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: the pages of one waiting report are the same bytes under the same id until each is accepted.

Through the CronJob's own entry, with an append command that answers a request id as the ledger does, and a stop at
each write of the report's state and after each append.
"""

from __future__ import annotations

import contextlib
import json
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_waiting_report
from tests.nodes.node_lane_fill_tick_effect.test_held_job_is_reported_until_settled import (
    _World,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import T0

pytestmark = pytest.mark.unit

# Answers as the ledger does: the same rows under a held id are a duplicate, other rows under it are refused. A file
# named ``fail`` holds a text; a request whose rows carry it is not taken.
_APPEND = """\
import json, os, sys
log, fail = sys.argv[1], sys.argv[2]
rows = sys.stdin.read()
request = sys.argv[sys.argv.index("--request-id") + 1]
if os.path.exists(fail) and open(fail).read() in rows:
    with open(log + ".failed", "a") as out:
        out.write(json.dumps(rows) + "\\n")
    sys.stderr.write("broker down")
    sys.exit(1)
held = {}
if os.path.exists(log):
    for line in open(log):
        each = json.loads(line)
        held[each["request_id"]] = each["rows"]
if request in held:
    if held[request] != rows:
        sys.stderr.write("request id already belongs to different rows")
        sys.exit(65)
    print(json.dumps({"status": "duplicate"}))
else:
    with open(log, "a") as out:
        out.write(json.dumps({"request_id": request, "rows": rows}) + "\\n")
    print(json.dumps({"status": "accepted"}))
"""

_OLD_LINES = 9
#: A page this small makes several of a few lines.
_PAGE_CHARS = 300


@pytest.fixture(autouse=True)
def _small_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime_waiting_report, "APPEND_CHARS", _PAGE_CHARS)


def _world(tmp_path: Path) -> _World:
    """A pass that has sent three lines, beside enough held lines for a report of several pages."""
    world = _World(tmp_path, answers=True)
    world.ledger.script.write_text(_APPEND, encoding="utf-8")
    world.run(0)
    queue = world.lab.queue
    for n in range(_OLD_LINES):
        lane = f"q-old-{n:04d}"
        queue.put_document(
            lane, f"{lane}\tOMN-{1000 + n}\tomnimarket\tlab\t-\tfix it\tsonnet"
        )
        queue.enqueue([lane])
        read = queue._store.load(f"workqueue:lease:{lane}")
        stamp = (T0 - timedelta(days=2, seconds=n)).isoformat()
        row = {"state": "done", "started_at": stamp, "placed_at": stamp}
        row |= {"send_no": 1, "start": "unresolved"}
        assert queue._write(lane, read.version, row)
    return world


def _pages(world: _World) -> list[str]:
    return [row.partition(" | held=")[2] for row in world.held_messages()]


def _assert_told_once(world: _World) -> None:
    pages = _pages(world)
    assert len(pages) > 1
    numbers = sorted(page.split(" ", 2)[1] for page in pages)
    total = len(pages)
    assert numbers == sorted(f"page={n}/{total}:" for n in range(1, total + 1))


def test_a_page_that_failed_is_sent_again_as_it_was(tmp_path: Path) -> None:
    world = _world(tmp_path)
    world.ledger.fail.write_text("page=2/", encoding="utf-8")
    world.run(1200)
    (first, *rest) = world.held_messages()
    assert " page=1/" in first
    assert all(" page=2/" not in each for each in rest)
    world.ledger.fail.unlink()
    world.run(2400)
    _assert_told_once(world)
    failed = Path(f"{world.ledger.log}.failed").read_text().splitlines()
    assert json.loads(failed[0]) in world.held_messages()
    world.run(3600)
    _assert_told_once(world)


def test_a_first_page_that_failed_does_not_hold_back_the_next(tmp_path: Path) -> None:
    world = _world(tmp_path)
    world.ledger.fail.write_text("page=1/", encoding="utf-8")
    world.run(1200)
    assert world.held_messages()
    assert all(" page=1/" not in each for each in world.held_messages())
    world.ledger.fail.unlink()
    world.run(2400)
    assert sorted(page.split(" ", 2)[1] for page in _pages(world)) == sorted(
        f"page={n}/{len(_pages(world))}:" for n in range(1, len(_pages(world)) + 1)
    )


class _StoppedError(BaseException):
    """Not an Exception: the report's own guard must not swallow a stopped program."""


@pytest.mark.parametrize("stop_at", range(3))
@pytest.mark.parametrize("when", ["before-the-write", "after-the-write"])
def test_a_stop_at_a_write_of_the_report_tells_no_page_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_at: int, when: str
) -> None:
    world = _world(tmp_path)
    real = HandlerFloorFillWorkQueue.put_document
    writes = [0]

    def put(queue: HandlerFloorFillWorkQueue, item: str, text: str) -> None:
        stop = item == "@waiting-report" and writes[0] == stop_at
        if item == "@waiting-report":
            writes[0] += 1
        if stop and when == "before-the-write":
            raise _StoppedError
        real(queue, item, text)
        if stop:
            raise _StoppedError

    monkeypatch.setattr(HandlerFloorFillWorkQueue, "put_document", put)
    with contextlib.suppress(_StoppedError):
        world.run(1200)
    monkeypatch.setattr(HandlerFloorFillWorkQueue, "put_document", real)
    world.run(2400)
    world.run(3600)
    _assert_told_once(world)
    state = json.loads(world.lab.queue.document("@waiting-report") or "{}")
    assert len(state["held"]) == _OLD_LINES + 3
    assert not state.get("pending")
    assert len({json.dumps(row) for row in world.held_messages()}) == len(
        world.held_messages()
    )
