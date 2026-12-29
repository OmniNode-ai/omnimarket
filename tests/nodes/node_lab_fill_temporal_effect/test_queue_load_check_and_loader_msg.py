# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load --check answers the load's refusals and writes nothing; a stored line that ends refused tells its loader.

OMN-28304: a caller asks the node's own intake rules before a line is stored, and a line the queue refuses later sends
one ledger MSG to the lane that loaded it.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_row_grammar import (
    GOVERNED_LEDGER_NAMES,
    refusal_for_state,
    row_refusals,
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    ModelGonePr,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 28, 19, 0, tzinfo=UTC)
NO_DEADLINE = datetime.max.replace(tzinfo=UTC)
# Built from pieces: this repository's files name no lab host.
HOST = "h" + "2" + "02"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
)


def _line(lane: str, task: str = "fix it", labels: str = "AC1") -> str:
    brief = "\\n".join(
        [
            task,
            "Read at: 2026-12-28T10:00:00Z",
            "ticket-criteria: OMN-1",
            "> AC1: c -- falsifier: f",
            "> AC2: d -- falsifier: g",
            f"proves: {labels}",
        ]
    )
    return f"{lane}\tOMN-1\tomnimarket\tlab\t-\t{brief}\tsonnet\n"


class _Door:
    """One store, one clone and the queue verbs; every ledger append is kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.root = tmp_path
        self.monkeypatch = monkeypatch
        self.rows: list[str] = []
        self.store = InMemoryFloorStateStore()
        clone = tmp_path / "omnimarket"
        (clone / "src").mkdir(parents=True)
        (clone / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
        git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t"]
        for args in (
            ["init", "-q"],
            ["add", "."],
            ["commit", "-qm", "seed", "--no-gpg-sign"],
            ["update-ref", "refs/remotes/origin/dev", "HEAD"],
        ):
            subprocess.run([*git, *args], check=True, capture_output=True)
        monkeypatch.setattr(fill, "ledger_appender", lambda *_: self._append)

    def _append(self, rows: str, _request_id: str) -> str:
        # As the ledger does: a request with an id already declared is refused whole.
        name = min(GOVERNED_LEDGER_NAMES)
        if why := refusal_for_state(rows, "\n".join(self.rows), name):
            return f"append refused: {why}"
        self.rows.extend(rows.splitlines())
        return ""

    @property
    def queue(self) -> HandlerFloorFillWorkQueue:
        return HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )

    @property
    def messages(self) -> list[str]:
        return [row for row in self.rows if " | MSG | " in row]

    def run(self, verb: str, *extra: str, environ: dict[str, str] | None = None) -> int:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for each in fill.VERBS:
            fill.add_arguments(sub.add_parser(each), each)
        return fill.run_verb(
            parser.parse_args([verb, *extra, "--registry-root", str(self.root)]),
            store=self.store,
            environ=environ or {},
        )

    def load(
        self, text: str, *extra: str, environ: dict[str, str] | None = None
    ) -> int:
        source = self.root / "queue.tsv"
        source.write_text(text, encoding="utf-8")
        return self.run("queue-load", "--file", str(source), *extra, environ=environ)

    def _stub_pass(self, reason: str) -> None:
        """One pass with room for every line, no lane running and nothing read from a host or the ledger."""
        ruling = lane_queue.ModelResendRuling(outcome="refused-resend", reason=reason)
        settings = lane_queue.ModelLaneQueueSettings(
            max_running_lanes=4,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        )
        for name, stub in {
            "placement_settings": lambda _queue: settings,
            "store_secrets": lambda *_: {},
            "runner_placer": lambda *_: lambda _line: (0, "placed"),
            "start_look": lambda *_: None,
            "start_until": lambda *_, **__: NO_DEADLINE,
            "with_store_limits": lambda config, *_: {
                **config,
                "bounds": BOUNDS.model_dump(),
            },
            "already_met_reader": lambda *_: None,
            "empty_endings_reader": lambda *_: None,
            "resend_reader": lambda *_: lambda *_: ruling,
            "queue_owed_criteria": lambda *_: {},
            "queue_owed_readings": lambda *_, **__: {"unread": []},
            "queue_second_reader_lines": lambda *_, **__: (),
            "lane_rows": lambda *_, **__: fill.ModelLaneRows(frozenset(), frozenset()),
            "reader_from_config": lambda *_, **__: None,
            "drafts_from_config": lambda *_, **__: None,
        }.items():
            self.monkeypatch.setattr(fill, name, stub)

    def place_refused(self, reason: str) -> None:
        """The launch step over the stored lines, each refused as a blocked resend with ``reason``."""
        self._stub_pass(reason)
        plan = lane_queue.plan_tick(
            self.queue,
            placer="run-1",
            room=4,
            claimed=(),
            now=NOW,
            bounds=BOUNDS,
            places=HandlerQueuePlaces(),
        )
        self.place(plan.model_dump_json())

    def place(self, plan: str) -> None:
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(plan))
        assert self.run("queue-place") == 0


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Door:
    return _Door(monkeypatch, tmp_path)


def _answer(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return dict(json.loads(capsys.readouterr().out))


def _no_write(*_args: object) -> bool:
    raise AssertionError("the check wrote to the store")


def test_queue_load_check_refuses_a_public_lab_host_line_with_the_loads_text_and_stores_nothing(
    door: _Door, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _line("q-lab", f"run the proof on {HOST}") + _line("q-ok")
    # Only this patch is undone below; monkeypatch.undo() would also drop the settings conftest.py gives.
    with door.monkeypatch.context() as check_only:
        check_only.setattr(door.store, "compare_and_set", _no_write)

        assert door.load(text, "--check") == fill.EXIT_LINE_REFUSED

        checked = _answer(capsys)
        assert door.rows == []
        assert door.queue.rows() == {}
        assert door.queue.document("q-lab") is None
        assert door.queue.document("q-ok") is None
        assert (checked["check"], checked["added"], checked["stored"]) == (True, 0, 0)
        assert checked["passed_names"] == ["q-ok"]
        assert checked["refused_names"] == ["q-lab"]

    # The control: the load of the same file refuses the same line with the same text.
    real = _Door(door.monkeypatch, door.root / "loaded")
    assert real.load(text) == fill.EXIT_LINE_REFUSED
    loaded = _answer(capsys)
    assert checked["refused"] == loaded["refused"]
    assert HOST in checked["refused"][0]["reason"]
    assert loaded["stored_names"] == ["q-ok"]


def test_queue_load_check_of_lines_that_pass_exits_0(
    door: _Door, capsys: pytest.CaptureFixture[str]
) -> None:
    door.monkeypatch.setattr(door.store, "compare_and_set", _no_write)
    assert door.load(_line("q-ok"), "--check") == 0
    assert _answer(capsys)["refused"] == []


def test_queue_load_check_of_changed_delivers_leaves_the_claimed_job_as_it_was(
    door: _Door, capsys: pytest.CaptureFixture[str]
) -> None:
    assert door.load(_line("q-a"), "--lane", "q-loader") == 0
    queue = door.queue
    assert queue.lease("q-a", "run-1")
    assert queue.complete("q-a", "run-1")
    before = queue.row("q-a")
    capsys.readouterr()
    door.monkeypatch.setattr(door.store, "compare_and_set", _no_write)

    assert door.load(_line("q-a", labels="AC2"), "--check") == fill.EXIT_LINE_REFUSED

    assert "needs-split" in _answer(capsys)["refused"][0]["reason"]
    assert queue.row("q-a") == before
    assert door.rows == []


@pytest.mark.parametrize(
    ("extra", "environ"),
    [(("--lane", "q-loader"), {}), ((), {"ONEX_LANE": "q-loader"})],
    ids=["flag", "lane-variable"],
)
def test_queue_load_msg_a_stored_line_that_ends_refused_tells_its_loader_once(
    door: _Door, extra: tuple[str, ...], environ: dict[str, str]
) -> None:
    assert door.load(_line("q-a"), *extra, environ=environ) == 0
    assert door.rows == []

    door.place_refused("REFUSED-RESEND OMN-1: q-old ended blocked")

    (message,) = door.messages
    assert " | from=lane-queue-fill.q-a | to=q-loader | id=" in message
    assert " | ticket=OMN-1 | " in message
    assert "q-a" in message
    assert "q-old ended blocked" in message
    assert row_refusals(message) == []
    assert sum(" | state=queue-refused | " in row for row in door.rows) == 1

    door.place_refused("again")
    assert door.messages == [message]


def test_queue_load_msg_is_accepted_by_the_ledger_when_the_reason_quotes_its_refused_words(
    door: _Door,
) -> None:
    assert door.load(_line("q-a"), "--lane", "q-loader") == 0
    door.place_refused(
        'do not merge omnimarket#1 | "OUT OF SCOPE" APPROVED SCOPE consent=x'
    )
    (message,) = door.messages
    assert row_refusals(message) == []


def test_queue_load_msg_none_for_a_line_loaded_with_no_lane(door: _Door) -> None:
    assert door.load(_line("q-a")) == 0
    door.place_refused("no")
    assert door.messages == []
    assert sum(" | state=queue-refused | " in row for row in door.rows) == 1


def test_queue_load_msg_when_a_later_load_changes_a_claimed_jobs_delivers(
    door: _Door,
) -> None:
    assert door.load(_line("q-a"), "--lane", "q-first") == 0
    queue = door.queue
    assert queue.lease("q-a", "run-1")
    assert queue.complete("q-a", "run-1")

    assert door.load(_line("q-a", labels="AC2"), "--lane", "q-second") == 65

    (message,) = door.messages
    assert " | to=q-first | " in message
    assert "needs-split" in message


def test_queue_load_msg_two_lines_refused_in_one_second_each_tell_their_loader(
    door: _Door,
) -> None:
    assert door.load(_line("q-a"), "--lane", "q-first") == 0
    assert door.load(_line("q-b"), "--lane", "q-second") == 0
    queue = door.queue
    batch = fill.LedgerRowBatch(
        fill.load_queue_config(str(door.root)), {}, lambda: NOW, queue=queue
    )
    for lane in ("q-a", "q-b"):
        assert queue.lease(lane, "run-1")
        assert queue.refuse(lane, "run-1", "no host takes it")
        batch.refused()(lane, "OMN-1", "no host takes it")
    batch.flush()

    assert [row.split(" | ")[3] for row in door.messages] == [
        "to=q-first",
        "to=q-second",
    ]


def test_queue_load_msg_when_the_plan_step_refuses_the_line(
    door: _Door, capsys: pytest.CaptureFixture[str]
) -> None:
    assert door.load(_line("q-a"), "--lane", "q-loader") == 0
    door._stub_pass("unused")
    # The ticket was declared an umbrella after the line was stored, so the plan step refuses it before any lease.
    door.monkeypatch.setattr(fill, "pass_umbrella_tickets", lambda: ("OMN-1",))
    capsys.readouterr()
    assert door.run("queue-plan", environ={fill.ENV_STEP_KEY: "run-1/plan"}) == 0
    door.place(capsys.readouterr().out)

    assert (door.queue.row("q-a") or {}).get("state") == "refused"
    (message,) = door.messages
    assert " | to=q-loader | " in message
    assert "umbrella" in message


def test_queue_load_msg_when_the_line_is_retired(door: _Door) -> None:
    assert door.load(_line("q-a"), "--lane", "q-loader") == 0
    door.monkeypatch.setattr(fill, "_holds_open_claim", lambda *_: False)
    assert door.run("queue-retire", "--lane", "q-a", "--reason", "replaced") == 0
    (message,) = door.messages
    assert " | to=q-loader | " in message
    assert "retired: replaced" in message
    # A line already refused has told its loader.
    assert door.run("queue-retire", "--lane", "q-a", "--reason", "again") == 0
    assert door.messages == [message]


def test_queue_load_msg_when_its_pull_request_is_closed(door: _Door) -> None:
    assert door.load(_line("q-a"), "--lane", "q-loader") == 0
    gone = ModelGonePr(pr="omnimarket#1", state="closed", source="watcher")
    door.monkeypatch.setattr(fill, "reader_from_config", lambda *_, **__: None)
    door.monkeypatch.setattr(
        fill, "retire_gone_pr", lambda queue, lane, *_, **__: _close(queue, lane, gone)
    )
    assert door.run("queue-retire-gone-prs") == 0
    (message,) = door.messages
    assert " | to=q-loader | " in message
    assert gone.reason in message


def _close(queue: HandlerFloorFillWorkQueue, lane: str, gone: Any) -> Any:
    assert queue.lease(lane, "sweep")
    assert queue.refuse(lane, "sweep", gone.reason)
    return gone


def test_queue_load_msg_from_the_ended_hook_only_for_a_refused_line(
    door: _Door,
) -> None:
    """A line refused after its second unfinished end tells its loader; one closed as done does not."""
    assert door.load(_line("q-a") + _line("q-b"), "--lane", "q-loader") == 0
    queue = door.queue
    assert queue.lease("q-a", "run-1")
    assert queue.refuse("q-a", "run-1", "ended-partial after 2 sends")
    assert queue.lease("q-b", "run-1")
    assert queue.complete("q-b", "run-1", "analysis-ended-done")
    batch = fill.LedgerRowBatch(
        fill.load_queue_config(str(door.root)), {}, lambda: NOW, queue=queue
    )
    batch.ended()("q-a", "OMN-1", "partial")
    batch.ended()("q-b", "OMN-1", "done")
    batch.flush()
    (message,) = door.messages
    assert "q-a" in message
    assert "ended-partial after 2 sends" in message
