# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job's scope is set when the job is made: the delivers list of a queue line (OMN-28005)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    intake_problems,
)

pytestmark = pytest.mark.unit

#: The runner's own reading of a ``proves:`` line into the CLAIM's ``delivers=`` cell.
RUNNER_PROVES = re.compile(
    r"(?im)^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC[0-9]+(?:[ \t]*,[ \t]*AC[0-9]+)*)[ \t]*$"
)
QUOTE = (
    "ticket-criteria: OMN-1\n"
    "> - [x] AC1: done already -- falsifier: pytest tests/a.py\n"
    "> - [ ] AC2: the door refuses -- falsifier: pytest tests/a.py\n"
    "> - [ ] AC3: the read answers -- falsifier: pytest tests/a.py\n"
    "> - [ ] AC4: integrated: the lab shows it -- falsifier: read the receipt\n"
)


def _brief(proves: str, kind: str = "") -> str:
    return f"{kind}fix it\n{QUOTE}proves: {proves}\nRead at: 2026-12-14T19:00:00Z"


def _line(lane: str, proves: str) -> str:
    brief = _brief(proves).replace("\n", "\\n")
    return f"{lane}\tOMN-1\tomnimarket\tlab\t-\t{brief}\tsonnet\n"


class _Door:
    """The queue verbs over one store, with a ledger whose rows the test sets."""

    def __init__(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.tmp_path = tmp_path
        self.capsys = capsys
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )
        self.rows: list[dict[str, str]] = []

    def run(self, verb: str, *extra: str) -> tuple[int, dict[str, Any]]:
        reader = self.tmp_path / "reader.py"
        answer = {"status": "ok", "truncated": False, "rows": self.rows}
        reader.write_text(f"import json\nprint(json.dumps({answer!r}))\n")
        cfg = fill.load_queue_config(str(self.tmp_path))["lane_rows"]
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for name in fill.VERBS:
            fill.add_arguments(sub.add_parser(name), name)
        args = parser.parse_args([verb, *extra, "--registry-root", str(self.tmp_path)])
        code = fill.run_verb(
            args,
            store=self.store,
            placement_check=lambda _line: (),
            environ={cfg["command_env"]: f"{sys.executable} {reader}"},
        )
        out = self.capsys.readouterr().out
        return code, json.loads(out) if out else {}

    def load(self, *lines: str) -> tuple[int, dict[str, Any]]:
        source = self.tmp_path / "queue.tsv"
        source.write_text("".join(lines), encoding="utf-8")
        return self.run("queue-load", "--file", str(source))

    def claim(self, lane: str, kind: str = "CLAIM") -> None:
        stamp = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
        self.rows.append(
            {
                "row_type": kind,
                "row_lane": lane,
                "raw_row": f"{stamp} | {kind} | lane={lane} | ticket=OMN-1",
            }
        )

    def place(self, lane: str) -> None:
        assert self.queue.lease(lane, "run-1")
        assert self.queue.complete(lane, "run-1")
        self.claim(lane)


@pytest.fixture
def door(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> _Door:
    return _Door(tmp_path, capsys)


def test_queue_load_stores_the_proves_labels_as_the_job_s_delivers_list(
    door: _Door,
) -> None:
    assert door.load(_line("q-a", "AC2, AC3"))[0] == 0
    stored = door.queue.document("@delivers/q-a")
    assert stored is not None
    assert json.loads(stored) == ["AC2", "AC3"]


@pytest.mark.parametrize("proves", ["AC2", "AC2, AC3", "AC2 AC3"])
def test_the_launch_text_gives_the_runner_the_whole_list(proves: str) -> None:
    line = lane_queue.parse_line(_line("q-a", proves))
    read = [
        label.strip()
        for found in RUNNER_PROVES.finditer(lane_queue.task_text(line))
        for label in found[1].split(",")
    ]
    assert list(dict.fromkeys(read)) == re.findall(r"AC\d+", proves)


def test_a_list_may_change_before_the_claim(door: _Door) -> None:
    assert door.load(_line("q-a", "AC2"))[0] == 0
    assert door.load(_line("q-a", "AC3"))[0] == 0
    assert json.loads(door.queue.document("@delivers/q-a") or "null") == ["AC3"]


@pytest.mark.parametrize("placed", [True, False])
def test_a_change_after_the_claim_is_refused_and_the_lane_ends_needs_split(
    door: _Door, placed: bool
) -> None:
    assert door.load(_line("q-a", "AC2, AC3"))[0] == 0
    before = door.queue.document("q-a")
    if placed:
        door.place("q-a")
    else:
        # The line went back to the queue after its lane claimed, so only the ledger shows the CLAIM.
        assert door.queue.lease("q-a", "run-1")
        assert door.queue.release("q-a", "run-1", "again")
        door.claim("q-a")
    code, answer = door.load(_line("q-a", "AC2"))
    assert code == fill.EXIT_LINE_REFUSED
    assert answer["refused_names"] == ["q-a"]
    assert "outcome=needs-split" in answer["refused"][0]["reason"]
    assert door.queue.document("q-a") == before
    assert json.loads(door.queue.document("@delivers/q-a") or "null") == ["AC2", "AC3"]
    row = door.queue.row("q-a") or {}
    assert row["state"] == "refused"
    assert str(row["reason"]).startswith("needs-split")
    # A second try is refused too: the refused line still holds the list its lane claimed.
    door.rows.clear()
    assert door.load(_line("q-a", "AC2"))[0] == fill.EXIT_LINE_REFUSED


def test_one_read_lists_each_open_label_with_its_holder_or_none(door: _Door) -> None:
    assert door.load(_line("q-a", "AC2"))[0] == 0
    code, answer = door.run("queue-scope", "--ticket", "OMN-1")
    assert code == 0
    assert answer["labels"] == {"AC2": "q-a", "AC3": "NONE", "AC4": "NONE"}
    door.place("q-a")
    assert door.run("queue-scope", "--ticket", "OMN-1")[1]["labels"]["AC2"] == "q-a"
    door.claim("q-a", "TERMINAL")
    assert door.run("queue-scope", "--ticket", "OMN-1")[1]["labels"]["AC2"] == "NONE"


def test_a_ticket_no_line_quotes_is_unread_never_empty(door: _Door) -> None:
    answer = door.run("queue-scope", "--ticket", "OMN-9")[1]
    assert answer["labels"] is None
    assert "OMN-9" in answer["unread"]


def test_a_line_mixing_the_two_kinds_of_label_is_told_the_split() -> None:
    (refusal,) = intake_problems("OMN-1", "-", _brief("AC2, AC4", kind="kind: code\n"))
    assert "one code line with `proves: AC2`" in refusal
    assert "one proving line with `proves: AC4` that waits for the merge" in refusal
    (alone,) = intake_problems("OMN-1", "-", _brief("AC4", kind="kind: code\n"))
    assert "split" not in alone
