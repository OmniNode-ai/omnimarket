# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20867 AC5 on the running tick: a reading it cannot take is sent, decided and stored in the lane queue.

Each test enters through ``runtime_hourly_tick_cli.dispatch``, the tick's own ingress: the contract wired effect
handler, the decision compute behind its command topic, and the lane queue over an in-memory store.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from collections.abc import Sequence
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator import runtime_floor_fill_work_queue
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers import (
    handler_hourly_tick,
    ledger_tick_store,
    unread_queue,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.handler_hourly_tick import (
    build_record_request,
)
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelHourlyTickRequest,
    ModelHourlyTickResult,
    ModelNewComments,
)
from omnimarket.nodes.node_hourly_tick_effect.runtime_hourly_tick_cli import dispatch
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lab_fill_temporal
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)

pytestmark = pytest.mark.unit

NOW = "2026-09-16T21:40:57Z"
#: What the tick's ingress raises when its handler refused; the cause is in the queued line.
TICK_FAILED = "HandlerHourlyTick"
WORK_ROW = "2026-09-16T21:10:00Z | CLAIM | lane=lane-b | inside"


def queue_commands(
    queue: HandlerFloorFillWorkQueue, store: InMemoryFloorStateStore
) -> object:
    """The two queue commands the tick runs, over one in-memory store.

    ``pending`` is the queue's own verb. ``queue-load`` needs the placement settings store, so its stand-in applies
    the load's line intake and stores what it accepts.
    """

    def run(
        argv: list[str], stdin: str, _timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if argv[1:] == ["-m", unread_queue.PENDING_MODULE, "pending"]:
            out = io.StringIO()
            with redirect_stdout(out):
                code = runtime_floor_fill_work_queue.main(["pending"], store=store)
            return subprocess.CompletedProcess(argv, code, out.getvalue(), "")
        assert argv[:4] == [
            sys.executable,
            "-m",
            unread_queue.QUEUE_MODULE,
            "queue-load",
        ]
        taken, refused = split_lines(stdin, require_read_at=True)
        queue.enqueue_documents(taken)
        answer = json.dumps({"stored_names": list(taken)})
        return subprocess.CompletedProcess(
            argv, 65 if refused else 0, answer, "".join(r.reason for r in refused)
        )

    return run


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> HandlerFloorFillWorkQueue:
    """The lane queue the tick reads and loads, over one in-memory store."""
    store = InMemoryFloorStateStore()
    lane_queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    # The queue's intake reads which tickets take one lane per criterion.
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    monkeypatch.setattr(unread_queue, "run_command", queue_commands(lane_queue, store))
    monkeypatch.setattr(
        ledger_tick_store, "append_row_via_bus", lambda *_a, **_k: (True, "accepted")
    )
    monkeypatch.setattr(
        handler_hourly_tick,
        "read_new_comments",
        lambda _since, _root: ModelNewComments(total=1, unattributed=1, complete=True),
    )
    return lane_queue


def ledger(monkeypatch: pytest.MonkeyPatch, *rows: str) -> None:
    def read(_reader: str, _hours: int) -> Sequence[str]:
        return rows

    monkeypatch.setattr(handler_hourly_tick, "read_ledger_rows_via_node", read)


def files_home(root: Path, pointer: str) -> Path:
    (root / "checkpoint.md").write_text("- 2026-09-16T21:00:00Z 60m checkpoint: x\n")
    (root / "pointer.txt").write_text(pointer + "\n")
    return root


def tick(root: Path, store: str = "files") -> ModelHourlyTickRequest:
    return ModelHourlyTickRequest.model_validate(
        {
            "registry_root": str(root),
            "checkpointFile": "checkpoint.md",
            "sweepStateFile": "pointer.txt",
            "stateStore": store,
            "now": NOW,
            "fireId": "fire-1",
        }
    )


def test_unread_reading_named_and_queued_by_the_running_tick_given_a_bad_pointer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(monkeypatch, WORK_ROW)
    root = files_home(tmp_path, "not-a-time")

    with pytest.raises(RuntimeError, match=TICK_FAILED):
        dispatch(tick(root), tmp_path / "state")

    ((lane, line),) = queue.documents().items()
    assert lane.startswith("q-tickunread-")
    assert (
        "unread sweep pointer: hourly-tick: probe field SWEEP_SINCE is not an ISO-Z"
        in line
    )
    # The line passed the queue's intake and waits there, so a placer can give it to one worker.
    assert queue.pending() == (lane,)
    # The tick wrote no checkpoint of its own.
    assert (root / "checkpoint.md").read_text().count("\n") == 1


def test_unread_reading_named_and_queued_once_by_the_running_tick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(monkeypatch, WORK_ROW)
    root = files_home(tmp_path, "not-a-time")

    for _ in range(2):
        with pytest.raises(RuntimeError, match=TICK_FAILED):
            dispatch(tick(root), tmp_path / "state")

    assert len(queue.documents()) == 1


def test_unread_reading_named_and_queued_every_reading_the_tick_cannot_take(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(monkeypatch)

    with pytest.raises(RuntimeError, match=TICK_FAILED):
        dispatch(tick(tmp_path), tmp_path / "state")

    (line,) = queue.documents().values()
    for name in ("checkpoint window start", "sweep pointer", "ledger rows"):
        assert f"unread {name}: " in line


def test_unread_reading_named_and_queued_from_a_bad_pointer_row_while_the_tick_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(
        monkeypatch,
        WORK_ROW,
        "2026-09-16T21:20:00Z | STATUS | lane=hourly-tick | state=hourly-sweep-pointer | sweep_since=oops | pointer",
    )

    result = dispatch(tick(tmp_path, "ledger"), tmp_path / "state")

    (lane,) = queue.pending()
    assert result.readbacks["repair"] == f"QUEUE-STORED: {lane}"
    assert "unread sweep pointer: " in queue.documents()[lane]
    assert result.phase == "prepared"


def test_unread_reading_named_and_queued_when_the_comment_read_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    def refuse(_since: str, _root: Path) -> ModelNewComments:
        raise RuntimeError("the ticketing node did not list comments")

    ledger(monkeypatch, WORK_ROW)
    monkeypatch.setattr(handler_hourly_tick, "read_new_comments", refuse)

    with pytest.raises(RuntimeError, match=TICK_FAILED):
        dispatch(tick(files_home(tmp_path, NOW)), tmp_path / "state")

    (line,) = queue.documents().values()
    assert "unread new comments: the ticketing node did not list comments" in line


def test_unread_reading_named_and_queued_nothing_by_a_tick_that_reads_all(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(monkeypatch, WORK_ROW)

    result = dispatch(tick(files_home(tmp_path, NOW)), tmp_path / "state")

    assert "repair" not in result.readbacks
    assert queue.documents() == {}


def test_unread_reading_named_and_queued_commands_the_queue_accepts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The two argument lists the tick runs parse on the queue's own entry points."""
    for main, argv in (
        (runtime_floor_fill_work_queue.main, ["pending", "--help"]),
        (
            runtime_lab_fill_temporal.main,
            ["queue-load", "--registry-root", "r", "--file", "-", "--help"],
        ),
    ):
        with pytest.raises(SystemExit) as stopped:
            main(argv)
        assert stopped.value.code == 0


REPAIR_LANE = "q-tickunread-20260916T203000Z"
REPAIR_CLAIM = f"2026-09-16T21:41:00Z | CLAIM | lane={REPAIR_LANE} | repairing"
REPAIR_END = f"2026-09-16T21:42:00Z | TERMINAL | lane={REPAIR_LANE} | done"


def record_failed_sweep(
    monkeypatch: pytest.MonkeyPatch, root: Path, store: str, *later: str
) -> ModelHourlyTickResult:
    """Prepare a tick that reads all, then record its failed sweep over a ledger holding ``later``."""
    ledger(monkeypatch, WORK_ROW)
    prepared = dispatch(tick(files_home(root, NOW), store), root / "state")
    ledger(monkeypatch, WORK_ROW, *later)
    request = build_record_request(
        prepared, '{"failed": true, "error_class": "timeout"}', "fire-1"
    )
    return dispatch(
        request.model_copy(update={"registry_root": root}), root / "state-record"
    )


@pytest.mark.parametrize("store", ["files", "ledger"])
def test_unread_reading_named_and_queued_no_second_worker_by_the_record_step(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
    store: str,
) -> None:
    result = record_failed_sweep(monkeypatch, tmp_path, store, REPAIR_CLAIM)

    assert result.readbacks["repair"].startswith("QUEUE-ALREADY-OPEN")
    assert queue.documents() == {}


@pytest.mark.parametrize("store", ["files", "ledger"])
def test_unread_reading_named_and_queued_by_the_record_step_once_the_worker_ended(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
    store: str,
) -> None:
    record_failed_sweep(monkeypatch, tmp_path, store, REPAIR_CLAIM, REPAIR_END)

    (line,) = queue.documents().values()
    assert "unread sweep: the sweep failed: error_class=timeout" in line


def test_unread_reading_named_and_queued_when_the_record_step_cannot_read_the_ledger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
) -> None:
    ledger(monkeypatch, WORK_ROW)
    prepared = dispatch(tick(files_home(tmp_path, NOW)), tmp_path / "state")

    def refuse(_reader: str, _hours: int) -> Sequence[str]:
        raise RuntimeError("the ledger reader did not answer")

    monkeypatch.setattr(handler_hourly_tick, "read_ledger_rows_via_node", refuse)
    request = build_record_request(
        prepared, '{"failed": true, "error_class": "timeout"}', "fire-1"
    )
    dispatch(
        request.model_copy(update={"registry_root": tmp_path}),
        tmp_path / "state-record",
    )

    (line,) = queue.documents().values()
    assert "unread ledger rows: the ledger reader did not answer" in line
    assert "unread sweep: " in line
