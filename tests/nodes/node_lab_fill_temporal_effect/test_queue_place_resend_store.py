# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-place refuses a resend of blocked work from the ledger store alone (OMN-28304).

The store's read command is a stand-in program: it takes the query on stdin and prints a canned answer, so the fill's own
read of the work-ledger query answer runs unchanged.
"""

from __future__ import annotations

import argparse
import io
import json
import shlex
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 19, 0, tzinfo=UTC)
NO_DEADLINE = datetime.max.replace(tzinfo=UTC)
TICKET = "OMN-28263"
# The door takes a line that names a criterion of its ticket (the text is the two characters a queue cell holds).
BRIEF = (
    f"## Task\\nfix it\\nticket-criteria: {TICKET}\\n"
    "> - [ ] AC1: a -- falsifier: `uv run pytest tests/test_a.py -q`\\nproves: AC1"
)
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=2,
    max_attempts=3,
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
)
_STORE = """\
import json, sys
answer, asked = sys.argv[1], sys.argv[2]
query = json.load(sys.stdin)
with open(asked, "a") as out:
    out.write(json.dumps(query) + "\\n")
spec = json.load(open(answer))
if spec.get("exit"):
    sys.stderr.write("reader unreadable\\n")
    sys.exit(spec["exit"])
if "raw" in spec:
    print(spec["raw"])
    sys.exit(0)
if "page_size" in query:
    sys.stderr.write("the read would take over 50000 rows from the store, so it was not read\\n")
    sys.exit(1)
rows = sorted(
    (r for r in spec["rows"] if r["row_type"] in query["kinds"]),
    key=lambda r: r["row_timestamp"],
)
cut = len(rows) >= query["limit"] or spec.get("truncated", False)
print(json.dumps({"status": spec.get("status", "ok"), "truncated": cut, "rows": rows[-query["limit"]:]}))
"""


@pytest.fixture
def _resend_store() -> None:
    """Replaces the directory's stand-in store: these tests run the real read."""


def _terminal(
    lane: str,
    at: str,
    outcome: str,
    cells: str = "",
    ticket: str = TICKET,
) -> dict[str, str]:
    raw = f"{at} | TERMINAL | lane={lane} | ticket={ticket} | outcome={outcome}{cells} | text"
    return {
        "row_type": "TERMINAL",
        "row_lane": lane,
        "row_timestamp": at,
        "raw_row": raw,
    }


BLOCKED = _terminal("q-old", "2026-12-24T08:47:40Z", "blocked")


class _Run:
    """The fill's queue-place step over one line, the placer faked and the ledger store a stand-in program."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        answer: dict[str, object] | None,
        *,
        brief: str = BRIEF,
        repo: str = "omnimarket",
        host: str = "lab",
    ) -> None:
        self.placed: list[str] = []
        self.rows: list[str] = []
        self.asked = tmp_path / "asked.jsonl"
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(), now=lambda: NOW, lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(
            {"q-a": f"q-a\t{TICKET}\t{repo}\t{host}\t-\t{brief}\tsonnet"}
        )
        monkeypatch.setattr(fill, "placement_settings", lambda _queue: None)
        monkeypatch.setattr(fill, "store_secrets", lambda *_: {})
        monkeypatch.setattr(fill, "runner_placer", lambda *_: self._place)
        monkeypatch.setattr(fill, "ledger_appender", lambda *_: self._append)
        monkeypatch.setattr(fill, "start_until", lambda *_, **__: NO_DEADLINE)
        monkeypatch.setattr(fill, "already_met_reader", lambda *_: None)
        monkeypatch.setattr(fill, "empty_endings_reader", lambda *_: None)
        config = fill.load_queue_config(str(tmp_path))
        environ: dict[str, str] = {}
        if answer is not None:
            program = tmp_path / "store.py"
            program.write_text(_STORE)
            spec = tmp_path / "answer.json"
            spec.write_text(json.dumps(answer))
            environ[config["lane_rows"]["command_env"]] = shlex.join(
                [sys.executable, str(program), str(spec), str(self.asked)]
            )
            # The stand-in takes no reader flags.
            config["lane_rows"]["command_args"] = []
        plan = lane_queue.plan_tick(
            self.queue,
            placer="run-1",
            room=1,
            claimed=(),
            now=NOW,
            bounds=BOUNDS,
            places=HandlerQueuePlaces(),
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(plan.model_dump_json()))
        args = argparse.Namespace(verb="queue-place", registry_root=str(tmp_path))
        self.answer = json.loads(
            fill._answer(args, config, self.queue, environ, lambda: NOW)
        )

    def _place(self, line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        self.placed.append(line.lane)
        return 0, "placed"

    def _append(self, row: str, _request_id: str) -> str:
        self.rows.append(row)
        return ""

    @property
    def placement(self) -> dict[str, object]:
        assert self.answer["placements"], self.answer
        return dict(self.answer["placements"][0])


def test_fill_refuses_blocked_resend_from_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, {"rows": [BLOCKED]})
    assert not list(tmp_path.rglob("*.md")), "the refusal comes from the store alone"
    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"
    reason = str(run.placement["reason"])
    assert reason.startswith(f"REFUSED-RESEND {TICKET}: ")
    assert "q-old" in reason
    assert run.queue.counts()["refused"] == 1
    assert any("q-old" in row for row in run.rows)
    (query,) = [json.loads(line) for line in run.asked.read_text().splitlines()]
    assert query["limit"] > 0
    assert "page_size" not in query
    assert (query["query"], query["kinds"], query["ticket"]) == (
        "rows",
        ["TERMINAL"],
        TICKET,
    )


@pytest.mark.parametrize(
    "cells",
    [
        " | repo=omnimarket",
        " | repo=OmniNode-ai/omnimarket",
        " | pr=omnimarket#12",
        " | host=host-a",
    ],
)
def test_fill_refuses_blocked_resend_from_store_for_the_same_repository_or_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cells: str
) -> None:
    row = _terminal("q-old", "2026-12-24T08:47:40Z", "blocked", cells)
    run = _Run(monkeypatch, tmp_path, {"rows": [row]})
    assert run.placement["outcome"] == "refused-resend"


@pytest.mark.parametrize(
    ("cells", "host"),
    [
        (" | repo=omnibase_spi", "lab"),
        (" | pr=omnibase_spi#2806", "lab"),
        (" | host=host-a", "host-b"),
    ],
)
def test_fill_refuses_blocked_resend_from_store_not_for_another_repository_or_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cells: str, host: str
) -> None:
    row = _terminal("q-old", "2026-12-24T08:47:40Z", "blocked", cells)
    run = _Run(monkeypatch, tmp_path, {"rows": [row]}, host=host)
    assert run.placed == ["q-a"]


@pytest.mark.parametrize("key", ["addresses-block", "different-task-from"])
def test_fill_refuses_blocked_resend_from_store_unless_the_line_names_the_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    run = _Run(
        monkeypatch, tmp_path, {"rows": [BLOCKED]}, brief=f"{BRIEF}\\n{key}=q-old"
    )
    assert run.placed == ["q-a"]


def test_fill_refuses_blocked_resend_from_store_when_the_line_names_a_longer_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(
        monkeypatch,
        tmp_path,
        {"rows": [BLOCKED]},
        brief=f"{BRIEF}\\naddresses-block=q-old-2",
    )
    assert run.placement["outcome"] == "refused-resend"


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [
            BLOCKED,
            _terminal("q-new", "2026-12-24T11:00:00Z", "handed-off"),
        ],
        [_terminal("q-old", "2026-12-24T08:47:40Z", "partial")],
    ],
)
def test_fill_refuses_blocked_resend_from_store_only_on_the_newest_blocked_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict[str, str]]
) -> None:
    run = _Run(monkeypatch, tmp_path, {"rows": rows})
    assert run.placed == ["q-a"]


OTHER_NEWER = _terminal(
    "q-else", "2026-12-24T12:00:00Z", "handed-off", ticket="OMN-24239"
)


@pytest.mark.parametrize("truncated", [False, True], ids=["whole", "cut"])
def test_fill_refuses_blocked_resend_from_store_past_a_newer_row_of_another_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, truncated: bool
) -> None:
    answer = {"rows": [BLOCKED, OTHER_NEWER], "truncated": truncated}
    run = _Run(monkeypatch, tmp_path, answer)
    assert run.placement["outcome"] == "refused-resend"
    assert "q-old" in str(run.placement["reason"])


def test_fill_refuses_blocked_resend_from_store_never_for_another_tickets_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = _terminal("q-else", "2026-12-24T12:00:00Z", "blocked", ticket="OMN-24239")
    run = _Run(monkeypatch, tmp_path, {"rows": [other]})
    assert run.placed == ["q-a"]


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"rows": [OTHER_NEWER], "truncated": True},
        {"exit": 69},
        {"raw": "not json"},
        {"status": "error", "rows": []},
    ],
    ids=[
        "no-read-command",
        "cut-without-the-ticket",
        "reader-exit",
        "not-an-answer",
        "error-status",
    ],
)
def test_fill_resend_reader_fault_holds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answer: dict[str, object] | None,
) -> None:
    # A file holding a blocked TERMINAL is on disk: the step neither opens it nor places past the fault.
    planted = tmp_path / "planted.md"
    planted.write_text(BLOCKED["raw_row"] + "\n")
    opened: list[str] = []
    real_open: Callable[..., IO[Any]] = io.open

    def recording(file: object, *args: Any, **kwargs: Any) -> IO[Any]:
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", recording)
    run = _Run(monkeypatch, tmp_path, answer)
    assert opened, "the recorder saw the step's own reads"
    assert str(planted) not in opened
    assert run.placed == []
    assert run.placement["outcome"] == "held-resend-unread"
    assert str(run.placement["reason"]).startswith("resend-unread: ")
    row = run.queue.row("q-a") or {}
    assert row["state"] == "released"
    assert int(row.get("attempts", 0)) == 0
    assert run.rows == []
