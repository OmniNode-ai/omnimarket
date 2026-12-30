# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load refuses a new name for work the queue already holds (OMN-22678).

The names, the ticket, the change and the head are a recorded pair: a line refused by a full host stayed queued, a copy
of it under the old name plus one letter was stored too, and both ran.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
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

FIRST = "q-rd9691-2250"
COPY = "q-rd9691-2250b"
TICKET = "OMN-28580"
PR = "omnimarket#9691"
HEAD = "21aee0c251fd2a630d67ef50d5b4a35bb4e851cf"
NEW_HEAD = "b84aa5a9b079e0637afaf3029da96a1b926386f5"


def _line(
    name: str,
    *,
    read_at: str = "2026-12-30T05:55:00Z",
    task: str = "Read the change as a second reader.",
    kind: str = "analysis",
    ticket: str = TICKET,
    pr: str = PR,
) -> str:
    brief = "\\n".join(
        [
            f"# Brief: {name} ({ticket})",
            f"Read at: {read_at}",
            f"kind: {kind}",
            f"cites-pr={PR}",
            task,
        ]
    )
    return "\t".join([name, ticket, "omnimarket", "-", pr, brief, "sonnet"])


def _copy(name: str = COPY, **said: Any) -> str:
    return _line(name, read_at="2026-12-30T07:16:00Z", **said)


class Lab:
    """One store, one watcher state and one ledger read command, all scratch."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.store = InMemoryFloorStateStore()
        self.rows = root / "ledger-rows.json"
        self.watcher = root / "watcher.json"
        self.rows.write_text("[]", encoding="utf-8")
        self.head(HEAD)
        reader = root / "ledger-read.py"
        reader.write_text(
            "import json, sys\n"
            "term = json.loads(sys.stdin.read())['term']\n"
            f"rows = json.loads(open({str(self.rows)!r}).read())\n"
            "print(json.dumps({'status': 'ok', 'truncated': False,"
            " 'lines': [r for r in rows if term in r]}))\n",
            encoding="utf-8",
        )
        self.environ = {
            "ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {reader}",
            "ONEX_PR_WATCHER_STATE": str(self.watcher),
        }

    def head(self, sha: str) -> None:
        facts = {"head_sha": sha, "base": "dev", "state": "OPEN", "draft": False}
        self.watcher.write_text(
            json.dumps({"prs": {PR: {"facts": facts}}}), encoding="utf-8"
        )

    def end_row(self, lane: str, outcome: str, head: str = HEAD) -> str:
        at = (datetime.now(UTC) + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = (
            f"{at} | TERMINAL | lane={lane} | ticket={TICKET} | outcome={outcome}"
            f" | pr={PR} | head={head}"
        )
        self.rows.write_text(json.dumps([row]), encoding="utf-8")
        return row

    def queue(self) -> HandlerFloorFillWorkQueue:
        return HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )

    def send(self, lane: str) -> None:
        queue = self.queue()
        assert queue.lease(lane, "placer")
        assert queue.complete(lane, "placer")

    def load(self, capsys: pytest.CaptureFixture[str], *lines: str) -> dict[str, str]:
        """Each refused line's reason by name."""
        source = self.root / "queue.tsv"
        source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for verb in fill.VERBS:
            fill.add_arguments(sub.add_parser(verb), verb)
        argv = ["queue-load", "--file", str(source), "--registry-root", str(self.root)]
        capsys.readouterr()
        fill.run_verb(parser.parse_args(argv), store=self.store, environ=self.environ)
        said = capsys.readouterr().out.strip().splitlines()[-1]
        return {r["lane"]: r["reason"] for r in json.loads(said)["refused"]}


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_renamed_copy_of_a_waiting_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    refused = lab.load(capsys, _copy())
    assert f"held by line {FIRST} (waiting)" in refused[COPY]
    assert lab.queue().document(COPY) is None


def test_a_copy_in_the_same_load_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = lab.load(capsys, _line(FIRST), _copy())
    assert list(refused) == [COPY]
    assert FIRST in refused[COPY]


def test_a_copy_that_kept_the_old_name_in_its_brief_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    kept_name = _copy(FIRST).replace(f"{FIRST}\t", f"{COPY}\t", 1)
    assert COPY in lab.load(capsys, kept_name)


def test_a_renamed_copy_of_a_leased_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    assert lab.queue().lease(FIRST, "placer")
    assert f"held by line {FIRST} (leased)" in lab.load(capsys, _copy())[COPY]


def test_a_renamed_copy_of_a_running_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    assert f"held by line {FIRST} (running)" in lab.load(capsys, _copy())[COPY]


def test_a_copy_of_a_line_that_ended_done_on_this_head_names_the_end_row(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    row = lab.end_row(FIRST, "done")
    refused = lab.load(capsys, _copy())
    assert "ended done" in refused[COPY]
    assert row.split(" | ")[0] in refused[COPY]
    assert f"lane={FIRST}" in refused[COPY]


def test_a_second_reader_of_a_new_head_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    lab.end_row(FIRST, "done")
    lab.head(NEW_HEAD)
    assert lab.load(capsys, _copy()) == {}


def test_a_copy_of_a_line_that_ended_partial_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    lab.end_row(FIRST, "partial")
    assert lab.load(capsys, _copy()) == {}


@pytest.mark.parametrize(
    "said",
    [
        {"task": "Repair the red check."},
        {"kind": "analysis\\nLane kind: open-ended"},
        {"ticket": "OMN-28204"},
        {"pr": "omnimarket#9614"},
    ],
    ids=["other-task", "other-kind", "other-ticket", "other-change"],
)
def test_other_work_under_a_new_name_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str], said: dict[str, str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    assert lab.load(capsys, _copy(**said)) == {}


def test_the_same_name_loads_again(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    assert lab.load(capsys, _line(FIRST, read_at="2026-12-30T07:16:00Z")) == {}


def test_the_handler_reads_the_queue_states_the_queue_writes() -> None:
    from omnimarket.nodes.node_floor_fill_orchestrator.handlers import (
        handler_floor_fill_work_queue as queue,
    )
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
        handler_queue_ticket_refusals as refusals,
    )

    for name in ("END_MARK", "STATE_DONE", "STATE_LEASED", "STATE_REFUSED"):
        assert getattr(refusals, name) == getattr(queue, name), name
