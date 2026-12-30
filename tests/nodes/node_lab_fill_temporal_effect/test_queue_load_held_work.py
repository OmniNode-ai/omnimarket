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
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    ModelWorkLedgerQueryRequest,
)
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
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


#: The ledger read command of the tests. It answers as the query node did when measured on 2026-12-30: ``lines_only``
#: with no ``page_size`` is refused, a plain rows read answers ``rows`` with no lines, and ``since`` narrows both.
READER = """
import json, sys
from pathlib import Path
here = Path(sys.argv[1])
asked = json.loads(sys.stdin.read())
(here / "asked.json").write_text(json.dumps(asked))
said = here / "answer.txt"
if said.exists():
    code, _, text = said.read_text().partition(chr(10))
    sys.stdout.write(text)
    sys.exit(int(code))
if asked.get("lines_only") and not asked.get("page_size"):
    sys.exit(1)
rows = [
    r
    for r in json.loads((here / "ledger-rows.json").read_text())
    if asked["term"] in r and r.split(" | ")[0] >= asked["since"]
]
lines = asked.get("lines_only")
print(json.dumps({"status": "ok", "truncated": False,
    "lines": rows if lines else [],
    "rows": [] if lines else [{"raw_row": r} for r in rows]}))
"""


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
        reader.write_text(READER, encoding="utf-8")
        self.environ = {
            "ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {reader} {root}",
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

    def end_rows(self, *cells: str) -> None:
        """End rows of ``FIRST``, one a second; the read answers them newest first."""
        start = datetime.now(UTC) + timedelta(seconds=2)
        rows = [
            f"{(start + timedelta(seconds=n)).strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f" | TERMINAL | lane={FIRST} | ticket={TICKET} | {said}"
            for n, said in enumerate(cells)
        ]
        self.rows.write_text(json.dumps(rows[::-1]), encoding="utf-8")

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


DONE_WITH_HEAD = f"outcome=done | pr={PR} | head={HEAD}"
#: The row the runner writes after the lane's own one: the same end, no head.
RUNNER_DONE = "closes-CLAIM=2026-12-30T07:17:08Z | outcome=done | host=h000"


def _sent(lab: Lab, capsys: pytest.CaptureFixture[str], line: str = "") -> None:
    assert lab.load(capsys, line or _line(FIRST)) == {}
    lab.send(FIRST)


@pytest.mark.parametrize(
    "rows",
    [(DONE_WITH_HEAD, RUNNER_DONE), (RUNNER_DONE, DONE_WITH_HEAD)],
    ids=["head-on-the-older-row", "head-on-the-newer-row"],
)
def test_any_end_row_of_the_send_gives_the_head(
    lab: Lab, capsys: pytest.CaptureFixture[str], rows: tuple[str, str]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(*rows)
    assert "ended done" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize(
    "rows",
    [
        (RUNNER_DONE,),
        ("outcome=done | head=", RUNNER_DONE),
        (DONE_WITH_HEAD, "outcome=partial"),
    ],
    ids=["no-row-names-a-head", "an-empty-head", "the-newest-outcome-is-not-done"],
)
def test_a_send_not_shown_done_on_this_head_is_loaded_again(
    lab: Lab, capsys: pytest.CaptureFixture[str], rows: tuple[str, ...]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(*rows)
    assert lab.load(capsys, _copy()) == {}


def test_two_end_rows_with_two_heads_hold_either_head(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(DONE_WITH_HEAD, f"outcome=done | head={NEW_HEAD}")
    assert COPY in lab.load(capsys, _copy())


@pytest.mark.parametrize("state", ["waiting", "leased", "running"])
@pytest.mark.parametrize(
    "copy",
    [COPY, f"{FIRST}a", f"{FIRST}-r2", "q-second-reader"],
    ids=["letter-added", "another-letter", "round", "another-name"],
)
def test_a_line_not_ended_holds_its_work_after_the_head_moved(
    lab: Lab, capsys: pytest.CaptureFixture[str], state: str, copy: str
) -> None:
    """The head counts only once the first line has ended."""
    assert lab.load(capsys, _line(FIRST)) == {}
    if state == "leased":
        assert lab.queue().lease(FIRST, "placer")
    if state == "running":
        lab.send(FIRST)
    lab.head(NEW_HEAD)
    assert f"held by line {FIRST} ({state})" in lab.load(capsys, _copy(copy))[copy]


@pytest.mark.parametrize(
    ("second_task", "refused"),
    [("Do part b.", False), ("Do part a.", True)],
    ids=["two-parts", "one-part-twice"],
)
def test_parts_of_one_job_are_two_orders(
    lab: Lab, capsys: pytest.CaptureFixture[str], second_task: str, refused: bool
) -> None:
    said = lab.load(
        capsys,
        _line(f"{FIRST}a", task="Do part a."),
        _line(f"{FIRST}b", task=second_task),
    )
    assert (f"{FIRST}b" in said) is refused


def test_a_done_line_with_no_change_holds_its_work_whatever_the_head(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    _sent(lab, capsys, _line(FIRST, pr="-"))
    lab.end_rows("outcome=done")
    assert "ended done" in lab.load(capsys, _copy(pr="-"))[COPY]


@pytest.mark.parametrize("state", ["done", "running"])
def test_an_unread_watcher_state_is_no_head(
    lab: Lab, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    """A done line is not shown done on the present head, so it loads; a running line stays held."""
    _sent(lab, capsys)
    lab.watcher.unlink()
    if state == "done":
        lab.end_rows(DONE_WITH_HEAD)
    assert (COPY in lab.load(capsys, _copy())) is (state == "running")


def test_the_handler_reads_the_queue_states_the_queue_writes() -> None:
    from omnimarket.nodes.node_floor_fill_orchestrator.handlers import (
        handler_floor_fill_work_queue as queue,
    )
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
        handler_queue_ticket_refusals as refusals,
    )

    for name in ("END_MARK", "STATE_DONE", "STATE_LEASED", "STATE_REFUSED"):
        assert getattr(refusals, name) == getattr(queue, name), name


def _closed_by_the_pass(lab: Lab, outcome: str) -> None:
    """The planning pass a minute after ``FIRST`` ended ``outcome``: its end row is older than the row the pass writes."""
    later = datetime.now(UTC) + timedelta(seconds=60)
    queue = HandlerFloorFillWorkQueue(
        store=lab.store, now=lambda: later, lease_ttl_seconds=600
    )
    lane_queue.plan_tick(
        queue,
        placer="pass-1",
        room=5,
        claimed={FIRST},
        now=later,
        bounds=lane_queue.ModelLaneQueueBounds(
            shortfall_percent=25,
            max_parallel=2,
            max_attempts=4,
            max_stop_answers_in_a_row=3,
            pool_host="lab",
            settle_seconds=900,
            claim_grace_seconds=900,
            claim_lookback_seconds=10800,
            max_restarts=1,
        ),
        crashed={FIRST: datetime.now(UTC) + timedelta(seconds=2)},
        why={FIRST: f"ended-{outcome}"},
        places=HandlerQueuePlaces(),
    )
    row = queue.row(FIRST) or {}
    assert (row["state"], row["reason"]) == ("done", f"analysis-ended-{outcome}")


@pytest.mark.parametrize("outcome", ["partial", "blocked", "failed"])
def test_a_read_only_line_the_pass_closed_unfinished_is_not_running(
    lab: Lab, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    _sent(lab, capsys)
    lab.end_row(FIRST, outcome)
    _closed_by_the_pass(lab, outcome)
    assert lab.load(capsys, _copy()) == {}


def test_the_end_row_read_is_one_the_query_node_accepts(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    _sent(lab, capsys)
    lab.load(capsys, _copy())
    asked = json.loads((lab.root / "asked.json").read_text(encoding="utf-8"))
    # The read command's client adds the correlation id.
    ModelWorkLedgerQueryRequest.model_validate({**asked, "correlation_id": uuid4()})


@pytest.mark.parametrize(
    "answer",
    [
        "1\n",
        "0\nnot json",
        '0\n{"status": "error", "rows": []}',
        '0\n{"status": "ok"}',
        '0\n{"status": "ok", "rows": null}',
        '0\n{"status": "ok", "rows": [{}]}',
        '0\n{"status": "ok", "rows": []}',
    ],
    ids=[
        "exit-1",
        "junk",
        "status-error",
        "no-rows",
        "null-rows",
        "row-without-text",
        "empty-rows",
    ],
)
def test_an_answer_with_no_end_row_leaves_the_line_running(
    lab: Lab, capsys: pytest.CaptureFixture[str], answer: str
) -> None:
    _sent(lab, capsys)
    lab.end_rows(DONE_WITH_HEAD)
    (lab.root / "answer.txt").write_text(answer, encoding="utf-8")
    assert f"held by line {FIRST} (running)" in lab.load(capsys, _copy())[COPY]
