# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592 AC2, through the CronJob's own entry with the ledger read and append commands replaced by scripts."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_waiting_report_omn28116 import (
    _lab,
    _Ledger,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import T0, _Lab

pytestmark = pytest.mark.unit

_READ = """\
import json, sys
query = json.load(sys.stdin)
rows = json.loads(open(sys.argv[1]).read())
answer = {"status": "ok", "truncated": False, "rows": rows, "matched": len(rows)}
print(json.dumps({**answer, "window_until": query.get("until")}))
"""


class _World:
    def __init__(self, tmp_path: Path, *, answers: bool) -> None:
        self.lab: _Lab = _lab(tmp_path)
        self.ledger = _Ledger(tmp_path)
        self.rows = tmp_path / "rows.json"
        self.rows.write_text("[]", encoding="utf-8")
        self.read = tmp_path / "read.py"
        self.read.write_text(_READ, encoding="utf-8")
        self.answers = answers
        self.now: datetime = T0

    def run(self, seconds: int) -> None:
        self.now = T0 + timedelta(seconds=seconds)
        self.lab.queue._now = lambda: self.now

        def make(settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
            def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str] | None:
                self.lab.sent.append(line.lane)
                return (0, f"PLACED lane={line.lane}") if self.answers else None

            return place

        env = {
            **self.ledger.env(),
            "ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {self.read} {self.rows}",
        }
        assert (
            main(
                [
                    "--state-dir",
                    str(self.lab.state),
                    "--plans-today-dir",
                    str(self.lab.plans),
                    "--min-lanes",
                    "30",
                    "--max-lanes",
                    "40",
                ],
                store=self.lab.store,
                environ=env,
                read_lanes=self.lab._read_lanes,
                settle_lanes=self.lab._settle_lanes,
                make_placer=make,
                now=lambda: self.now,
            )
            == 0
        )

    def held_messages(self) -> list[str]:
        return [row for row in self.ledger.messages() if " | held=" in row]

    def status_rows(self, state: str) -> list[str]:
        if not self.ledger.log.exists():
            return []
        return [
            row
            for line in self.ledger.log.read_text().splitlines()
            for row in json.loads(line)["rows"].splitlines()
            if f" | state={state} |" in row
        ]


@pytest.mark.parametrize("answers", [True, False])
def test_held_job_is_reported_until_settled(tmp_path: Path, answers: bool) -> None:
    world = _World(tmp_path, answers=answers)
    world.run(0)
    assert sorted(world.lab.sent) == ["q-1", "q-2", "q-3"]
    world.run(1200)
    (message,) = world.held_messages()
    assert " | held=3: " in message
    assert "q-1 age=1200s" in message
    assert len(world.status_rows("queue-held")) == 3
    world.run(2400)
    assert len(world.held_messages()) == 1
    assert len(world.status_rows("queue-held")) == 3
    stamp = (T0 + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    world.rows.write_text(
        json.dumps(
            [
                {
                    "row_type": "CLAIM",
                    "row_lane": "q-1",
                    "raw_row": f"{stamp} | CLAIM | lane=q-1",
                }
            ]
        ),
        encoding="utf-8",
    )
    # What the reading step of this pass finds counts from the next one.
    world.run(3600)
    world.run(4200)
    assert len(world.status_rows("queue-held-ended")) == 1
    assert (world.lab.queue.row("q-1") or {})["start"] == "started"
    assert sorted(world.lab.sent) == ["q-1", "q-2", "q-3"]


def test_held_job_is_reported_until_settled_oldest_first_and_once_more_is_listed(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path, answers=True)
    world.run(0)
    for lane, ago in (("q-1", 100), ("q-2", 300), ("q-3", 200)):
        read = world.lab.queue._store.load(f"workqueue:lease:{lane}")
        row = world.lab.queue.row(lane) or {}
        row["started_at"] = (T0 - timedelta(seconds=ago)).isoformat()
        world.lab.queue._write(lane, read.version, row)
    world.run(1200)
    (message,) = world.held_messages()
    held = message.partition(" | held=3: ")[2]
    assert [part.split()[0] for part in held.split("; ")] == ["q-2", "q-3", "q-1"]


def test_held_job_is_reported_until_settled_also_hundreds_of_held_lines_in_pages(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path, answers=True)
    world.run(0)
    queue = world.lab.queue
    count = 900
    for n in range(count):
        lane = f"q-old-{n:04d}"
        queue.put_document(
            lane,
            f"{lane}\tOMN-{1000 + n}\tomnimarket\tlab\t-\tfix it\tsonnet",
        )
        queue.enqueue([lane])
        read = queue._store.load(f"workqueue:lease:{lane}")
        stamp = (T0 - timedelta(days=2, seconds=n)).isoformat()
        row = {"state": "done", "started_at": stamp, "placed_at": stamp}
        row |= {"send_no": 1, "start": "unresolved"}
        assert queue._write(lane, read.version, row)
    world.run(1200)
    messages = world.held_messages()
    assert len(messages) > 1
    listed: list[str] = []
    for page, message in enumerate(messages, start=1):
        _, _, part = message.partition(f" | held={count + 3} ")
        assert part.startswith(f"page={page}/{len(messages)}: "), message[:200]
        listed += [each.split()[0] for each in part.split(": ", 1)[1].split("; ")]
    assert listed[:2] == [f"q-old-{count - 1:04d}", f"q-old-{count - 2:04d}"]
    assert sorted(listed) == sorted(
        [f"q-old-{n:04d}" for n in range(count)] + ["q-1", "q-2", "q-3"]
    )
    world.run(2400)
    assert world.held_messages() == messages
    assert sorted(world.lab.sent) == ["q-1", "q-2", "q-3"]


def test_held_job_is_reported_until_settled_also_when_its_hold_did_not_land(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, answers=True)
    world.run(0)
    monkeypatch.setattr(HandlerFloorFillWorkQueue, "hold", lambda *_: False)
    world.run(1200)
    (message,) = world.held_messages()
    assert " | held=3: " in message
