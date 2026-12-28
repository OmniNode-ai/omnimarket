# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: the frame around a sent line, through the real plan, launch and by-lane reader."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    send_reader,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    PLACED,
    T0,
    _Lab,
    _row,
    _stamp,
    _unnumbered,
)

pytestmark = pytest.mark.unit

_ANSWER = """\
import json, pathlib, sys
state = json.loads(pathlib.Path(sys.argv[1]).read_text())
query = json.load(sys.stdin)
rows = [
    r
    for r in state["rows"]
    if r["row_lane"] in query["lanes"]
    and query["since"] <= r["raw_row"].split(" | ")[0] <= query["until"]
]
answer = {"status": "ok", "truncated": state["cut"], "rows": rows, "matched": len(rows)}
print(json.dumps({**answer, "window_until": query["until"]}))
"""


class _Record:
    """The record and the runner's receipts, read by the real by-lane reader."""

    def __init__(self, lab: _Lab, tmp_path: Path) -> None:
        self.lab = lab
        self.cut = False
        self.script = tmp_path / "answer.py"
        self.script.write_text(_ANSWER, encoding="utf-8")
        self.state = tmp_path / "rows.json"
        self.receipts = tmp_path / "receipts"

    def pass_(self, run: str, room: int = 1, **more: Any) -> Any:
        self.state.write_text(
            json.dumps({"rows": self.lab.ledger, "cut": self.cut}), encoding="utf-8"
        )
        reader = send_reader(
            {
                "command_env": "READ",
                "command_args": [],
                "timeout_seconds": 60,
                "row_limit": 100,
                "receipts_dir_env": "RECEIPTS",
            },
            {
                "READ": f"{sys.executable} {self.script} {self.state}",
                "RECEIPTS": str(self.receipts),
            },
            lambda: self.lab.now,
        )
        return self.lab.run(
            run,
            room,
            send_reader=reader,
            on_transition=self.lab.owed.append,
            **more,
        )

    def receipt(
        self, run_id: str, start: datetime, end: datetime | None, **more: Any
    ) -> None:
        folder = self.receipts / "q-a"
        folder.mkdir(parents=True, exist_ok=True)
        body: dict[str, Any] = {
            "lane": "q-a",
            "run_id": run_id,
            "started_at": _stamp(start),
            "final": True,
            "placed": True,
            "status": "failed",
            "exit_code": 1,
        }
        if end is not None:
            body["ended_at"] = _stamp(end)
        body.update(more)
        (folder / f"{run_id}.json").write_text(json.dumps(body), encoding="utf-8")


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _held(tmp_path: Path, answer: tuple[int, str] | None = PLACED) -> _Record:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    return _Record(lab, tmp_path)


# A receipt carries no identity of a send, so it ends no hold.
def test_receipt_alone_keeps_the_hold_of_a_runner_that_died_before_claim(
    tmp_path: Path,
) -> None:
    record = _held(tmp_path)
    record.lab.at(1200)
    record.pass_("run-2")
    assert record.lab.row()["held_reason"]
    record.receipt("r1", _at(5), _at(60))
    record.lab.at(1800)
    record.pass_("run-3")
    assert record.lab.row()["start"] == "unresolved"
    assert record.lab.sent == ["q-a"]


@pytest.mark.parametrize(
    "case",
    [
        "none",
        "no-end",
        "not-final",
        "never-placed",
        "before-send",
        "long-after-send",
        "end-before-start",
        "two",
        "another-run-claimed",
    ],
)
def test_receipt_that_is_not_certain_keeps_the_hold(tmp_path: Path, case: str) -> None:
    record = _held(tmp_path)
    if case == "no-end":
        record.receipt("r1", _at(5), None)
    elif case == "not-final":
        record.receipt("r1", _at(5), _at(60), final=False)
    elif case == "never-placed":
        record.receipt("r1", _at(5), _at(60), placed=False)
    elif case == "before-send":
        record.receipt("r1", _at(-600), _at(60))
    elif case == "long-after-send":
        record.receipt("r1", _at(5000), _at(6000))
    elif case == "end-before-start":
        record.receipt("r1", _at(60), _at(5))
    elif case == "two":
        record.receipt("r1", _at(5), _at(60))
        record.receipt("r2", _at(6), _at(61))
    elif case == "another-run-claimed":
        record.receipt("r1", _at(5), _at(60))
        record.lab.ledger = [_row("CLAIM", "q-a", _at(10), " | run=r9")]
    record.lab.at(7000)
    record.pass_("run-2")
    row = record.lab.row()
    if case == "another-run-claimed":
        assert row["start"] == "started"  # by the claim, not by the receipt
    else:
        assert row["start"] == "unresolved"
    assert record.lab.sent == ["q-a"]


# R2: every reopening takes one validated winning event.
def _crash_rows(claim: int, end: int, run: str) -> list[dict[str, str]]:
    return [
        _row("CLAIM", "q-a", _at(claim), f" | run={run}"),
        _row("TERMINAL", "q-a", _at(end), f" | run={run} | outcome=blocked"),
    ]


def test_crash_beside_a_cut_reading_reopens_nothing(tmp_path: Path) -> None:
    record = _held(tmp_path)
    record.lab.ledger = _crash_rows(10, 60, "r1")
    record.cut = True
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a"]
    assert record.lab.row()["start"] == "unresolved"


def test_crash_older_than_a_newer_claim_reopens_nothing(tmp_path: Path) -> None:
    record = _held(tmp_path)
    record.lab.ledger = [
        *_crash_rows(10, 60, "r1"),
        _row("CLAIM", "q-a", _at(120), " | run=r2"),
    ]
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a"]


def test_crash_of_an_older_run_reopens_nothing(tmp_path: Path) -> None:
    record = _held(tmp_path)
    record.lab.ledger = _crash_rows(-600, 60, "r0")
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a"]


def test_crash_of_a_line_from_before_the_change_is_sent_again_as_before(
    tmp_path: Path,
) -> None:
    record = _held(tmp_path)
    _unnumbered(record.lab)
    record.lab.ledger = _crash_rows(10, 60, "r1")
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    record.lab.at(1800)
    record.pass_("run-3", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a", "q-a"]


def test_crash_of_this_send_is_sent_again_and_charged_once(tmp_path: Path) -> None:
    record = _held(tmp_path)
    record.lab.ledger = _crash_rows(10, 60, "r1")
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a", "q-a"]
    row = record.lab.row()
    assert (row.get("attempts", 0), row.get("restarts", 0)) == (0, 1)


# R3: a settlement survives a death, a second pass and a retirement.
def test_death_between_settlement_and_disposition_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _held(tmp_path)
    record.lab.ledger = [
        _row("STATUS", "q-a", _at(60), " | status=no-host | exit=75 | x")
    ]
    write = record.lab.queue._write
    writes: list[str] = []

    def dies_after_one(item: str, version: int, row: Any) -> bool:
        if writes:
            raise RuntimeError("the pass died")
        writes.append(item)
        return bool(write(item, version, row))

    monkeypatch.setattr(record.lab.queue, "_write", dies_after_one)
    record.lab.at(1200)
    with pytest.raises(RuntimeError):
        record.pass_("run-2")
    monkeypatch.setattr(record.lab.queue, "_write", write)
    record.lab.at(3000)
    record.pass_("run-3")
    assert record.lab.sent == ["q-a", "q-a"]
    assert record.lab.row()["host_state_ends"] == 1


def test_death_after_a_claim_settled_the_send_sends_nothing(tmp_path: Path) -> None:
    record = _held(tmp_path, answer=None)
    assert record.lab.queue.settle_start("q-a", 1, "started")
    record.lab.at(90000)
    record.pass_("run-2")
    assert record.lab.sent == ["q-a"]
    assert record.lab.row()["state"] == "done"


@pytest.mark.parametrize("other", ["started", "retired"])
def test_stale_verdict_changes_no_settled_send(tmp_path: Path, other: str) -> None:
    record = _held(tmp_path)
    if other == "retired":
        lane_queue.retire_line(
            record.lab.queue, "q-a", "operator", "gone", holds_claim=lambda _: False
        )
    else:
        assert record.lab.queue.settle_start("q-a", 1, "started")
    assert record.lab.queue.hold("q-a", 1, "stale") is False
    assert record.lab.queue.settle_start("q-a", 1, "failed") is False
    assert record.lab.row()["start"] == other


# R4: the host exception and one charge, on both roads, after the real second send.
_REFUSAL = " | status=intake-refused | host=none | exit=2 | REFUSED SITE-UNDECLARED x"
_HOST = " | status=no-host | exit=75 | x"


@pytest.mark.parametrize("answer", [PLACED, None])
def test_repairable_refusal_is_charged_exactly_once(
    tmp_path: Path, answer: tuple[int, str] | None
) -> None:
    record = _held(tmp_path, answer)
    record.lab.answer = PLACED
    record.lab.ledger = [
        _row(
            "STATUS",
            "q-a",
            _at(60),
            " | status=failed | host=none | exit=2 | the runner broke",
        )
    ]
    record.lab.at(1200)
    record.pass_("run-2")
    record.lab.at(3000)
    record.pass_("run-3")
    assert record.lab.sent == ["q-a", "q-a"]
    row = record.lab.row()
    assert (row.get("attempts", 0), row.get("restarts", 0)) == (1, 0)


@pytest.mark.parametrize("answer", [PLACED, None])
def test_host_exception_counts_and_the_same_proof_counts_nothing(
    tmp_path: Path, answer: tuple[int, str] | None
) -> None:
    record = _held(tmp_path, answer)
    record.lab.answer = PLACED
    record.lab.ledger = [_row("STATUS", "q-a", _at(60), _HOST)]
    for n, seconds in enumerate((1200, 3000, 5000), start=2):
        record.lab.at(seconds)
        record.pass_(f"run-{n}")
    row = record.lab.row()
    assert record.lab.sent == ["q-a", "q-a"]
    assert (row["host_state_ends"], row.get("attempts", 0), row.get("restarts", 0)) == (
        1,
        0,
        0,
    )


# R5: two owed reports, each with fixed bytes and its own acknowledgement.
def test_owed_rows_are_fixed_ordered_and_cleared_one_by_one(tmp_path: Path) -> None:
    record = _held(tmp_path)
    record.lab.at(1200)
    record.pass_("run-2")
    record.lab.at(2400)
    record.pass_("run-3")
    first, again = record.lab.owed
    assert first == again
    assert f" | since={_stamp(T0)} | " in first
    assert "age_s=" not in first
    record.lab.ledger = [_row("CLAIM", "q-a", _at(3000))]
    record.lab.at(3600)
    record.pass_("run-4")
    # The first is still undelivered: it is owed before the end of the hold.
    assert record.lab.owed[-1] == first
    assert record.lab.queue.clear_pending("q-a", "q-a/1/held")
    assert record.lab.queue.clear_pending("q-a", "q-a/1/held") is False
    record.lab.at(4200)
    record.pass_("run-5")
    ended = record.lab.owed[-1]
    assert "state=queue-held-ended " in ended
    record.lab.at(9000)
    record.pass_("run-6")
    assert record.lab.owed[-1] == ended
    assert record.lab.queue.clear_pending("q-a", "q-a/1/started")
    count = len(record.lab.owed)
    record.lab.at(9600)
    record.pass_("run-7")
    assert len(record.lab.owed) == count
