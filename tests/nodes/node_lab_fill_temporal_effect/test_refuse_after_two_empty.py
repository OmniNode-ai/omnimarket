# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-place sends no third job for a line whose earlier jobs ended with nothing to change (OMN-28209).

The ledger read is faked at the one place the fill asks it (``_ask``); the queue, the plan step and the launch step are
the real ones.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_empty_endings import (
    HandlerQueueEmptyEndings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_empty_endings import (
    ModelEmptyEndingsRequest,
    ModelEmptyEndingsSettings,
    ModelJobEnding,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
TICKET = "OMN-16"
NO_DEADLINE = datetime.max.replace(tzinfo=UTC)
SETTING: dict[str, object] = {"endings_in_a_row": 2, "lookback_seconds": 129600}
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
RECORDED = Path(__file__).with_name("recorded_job_endings.json")
RECORDED_SHA256 = "0a3226a9c03795afe3b5b12454ff19d9d81617a629675d1730bf5271dccb1982"
SETTER_CONTRACT = (
    Path(fill.__file__).parents[1] / "node_overlay_setting_set_effect" / "contract.yaml"
)


def _brief(*labels: str, ac1: str = "a", proves: bool = True) -> str:
    quoted = "".join(
        f"> - [ ] {label}: {ac1 if label == 'AC1' else 'b'} -- falsifier: `t`\n"
        for label in ("AC1", "AC2")
    )
    # A line that names no labels is a proving or analysis line: intake asks a code line for one.
    said = f"proves: {', '.join(labels)}" if proves and labels else "kind: analysis"
    return f"## Task\nfix a\nticket-criteria: {TICKET}\n{quoted}{said}"


def _document(lane: str, brief: str) -> str:
    flat = brief.replace("\n", "\\n")
    return "\t".join((lane, TICKET, "omnimarket", "lab", "-", flat, "sonnet"))


def _at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _job(
    lane: str,
    hours_ago: float,
    *,
    delivers: str = "AC1",
    outcome: str = "done",
    check: str = "NO-CHANGE",
) -> list[dict[str, str]]:
    """The CLAIM and TERMINAL rows of one earlier job."""
    claim = f"{_at(hours_ago + 0.5)} | CLAIM | lane={lane} | ticket={TICKET}"
    if delivers:
        claim += f" | delivers={delivers}"
    end = (
        f"{_at(hours_ago)} | TERMINAL | lane={lane} | ticket={TICKET}"
        f" | outcome={outcome}"
    )
    if check:
        end += f" | rsd-check={check}"
    return [
        {"row_type": kind, "row_lane": lane, "raw_row": raw}
        for kind, raw in (("CLAIM", claim), ("TERMINAL", end))
    ]


TWO_EMPTY = _job("q-old1", 3) + _job("q-old2", 2)


class _Ledger:
    """The ledger read command, faked over ``rows``."""

    def __init__(self, rows: Sequence[Mapping[str, str]], fail: str = "") -> None:
        self.rows = list(rows)
        self.fail = fail
        self.queries: list[dict[str, Any]] = []
        self.meanwhile: Callable[[], None] = lambda: None

    def __call__(
        self, _config: Mapping[str, Any], _argv: Sequence[str], query: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.queries.append(dict(query))
        self.meanwhile()
        which = "ticket" if "ticket" in query else "pass"
        if which == self.fail:
            raise fill.LaneQueueInputError("lane-rows: status=ok truncated=True")
        found = [
            r
            for r in self.rows
            if r["row_type"] in query["kinds"]
            and query.get("term", "") in r["raw_row"]
            and query["since"] <= r["raw_row"][:20]
        ]
        if query.get("lines_only"):
            return {"rows": [], "lines": [r["raw_row"] for r in found]}
        return {"rows": found}


class _Run:
    """One queue-place pass over the line ``q-a``; the earlier lanes are done lines of the same queue."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        rows: Sequence[Mapping[str, str]] = TWO_EMPTY,
        *,
        brief: str | None = None,
        earlier: Mapping[str, str] | None = None,
        setting: dict[str, object] | None = SETTING,
        fail: str = "",
        start_by: datetime = NO_DEADLINE,
        meanwhile: Callable[[_Run], None] | None = None,
    ) -> None:
        self.placed: list[lane_queue.ModelLaneQueueLine] = []
        self.rows: list[str] = []
        self.clock = [NOW]
        self.ledger = _Ledger(rows, fail)
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.clock[0],
            lease_ttl_seconds=600,
        )
        if meanwhile is not None:
            self.ledger.meanwhile = lambda: meanwhile(self)
        old = (
            {"q-old1": _brief("AC1"), "q-old2": _brief("AC1")}
            if earlier is None
            else earlier
        )
        for lane, text in old.items():
            self.queue.enqueue_documents({lane: _document(lane, text)})
            assert self.queue.lease(lane, "before")
            assert self.queue.complete(lane, "before")
        self.queue.enqueue_documents(
            {"q-a": _document("q-a", _brief("AC1") if brief is None else brief)}
        )
        store = InMemoryOverlayStore()
        monkeypatch.setattr(
            customer_path_settings, "declared_store_from_inputs", lambda *_: store
        )
        if setting is not None:
            asyncio.run(
                store.write_version(
                    {
                        "overlay_id": "lane_queue_empty_endings",
                        "document": setting,
                        "loaded_at": "2026-12-23T00:00:00+00:00",
                    }
                )
            )
        monkeypatch.setattr(fill, "_ask", self.ledger)
        monkeypatch.setattr(fill, "placement_settings", lambda _queue: None)
        monkeypatch.setattr(fill, "store_secrets", lambda *_: {})
        monkeypatch.setattr(fill, "runner_placer", lambda *_: self._place)
        monkeypatch.setattr(fill, "ledger_appender", lambda *_: self._append)
        monkeypatch.setattr(fill, "start_until", lambda *_, **__: start_by)
        self.config = fill.load_queue_config(str(tmp_path))
        self.environ = {str(self.config["lane_rows"]["command_env"]): "ledger query"}
        plan = plan_tick(
            self.queue,
            placer="run-1",
            room=1,
            claimed=tuple(old),
            now=NOW,
            bounds=BOUNDS,
            places=HandlerQueuePlaces(),
        )
        assert plan.take == ("q-a",)
        self.plan = plan.model_dump_json()
        self.monkeypatch = monkeypatch
        self.tmp_path = tmp_path
        self.answer = self.place_pass()

    def place_pass(self) -> dict[str, Any]:
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(self.plan))
        args = argparse.Namespace(verb="queue-place", registry_root=str(self.tmp_path))
        answer = fill._answer(
            args, self.config, self.queue, self.environ, lambda: self.clock[0]
        )
        return dict(json.loads(answer))

    def _place(self, line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        self.placed.append(line)
        return 0, "placed"

    def _append(self, row: str, _request_id: str) -> str:
        self.rows.extend(row.split("\n"))
        return ""

    @property
    def outcome(self) -> str:
        return str(self.answer["placements"][0]["outcome"])

    @property
    def sent(self) -> bool:
        return [line.lane for line in self.placed] == ["q-a"] and not self.rows


def test_refused_after_two_empty_the_line_ends_refused_with_one_row_naming_both_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path)
    assert run.placed == []
    assert run.outcome == "empty-endings"
    assert (run.queue.row("q-a") or {})["state"] == "refused"
    assert len(run.rows) == 1
    for cell in (
        "| STATUS |",
        "lane=q-a",
        "state=queue-refused",
        f"ticket={TICKET}",
        f"q-old1 at {_at(3)}",
        f"q-old2 at {_at(2)}",
    ):
        assert cell in run.rows[0]
    # A refused line waits for no placement, so the run is not short of one.
    assert run.answer["shortfall"] == ""


def test_refused_after_two_empty_one_read_for_the_pass_and_one_for_the_candidate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path)
    assert [query.get("ticket") for query in run.ledger.queries] == [None, TICKET]
    assert run.ledger.queries[1]["kinds"] == ["CLAIM", "TERMINAL"]


def test_refused_after_two_empty_no_candidate_read_for_a_ticket_with_one_empty_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, _job("q-old2", 2))
    assert run.sent
    assert len(run.ledger.queries) == 1


def test_refused_after_two_empty_a_line_naming_no_labels_matches_on_the_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The earlier jobs named no labels either: a job that delivered one label of two would not count.
    rows = _job("q-old1", 3, delivers="") + _job("q-old2", 2, delivers="")
    run = _Run(monkeypatch, tmp_path, rows, brief=_brief(proves=False))
    assert run.placed == []
    assert len(run.rows) == 1


def test_refused_after_two_empty_white_space_does_not_change_a_quoted_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spaced = _brief("AC1").replace("> - [ ] AC1: a ", ">  -  [ ]  AC1:  a  ")
    run = _Run(monkeypatch, tmp_path, brief=spaced)
    assert run.placed == []


def test_refused_after_two_empty_the_same_line_asked_twice_writes_one_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path)
    again = run.place_pass()
    assert again["placements"][0]["outcome"] == "already-settled"
    assert len(run.rows) == 1
    assert run.placed == []


def test_refused_after_two_empty_a_lease_lost_before_the_refusal_writes_no_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def taken_over(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=601)
        run.queue.lease("q-a", "run-2")

    run = _Run(monkeypatch, tmp_path, meanwhile=taken_over)
    assert run.outcome == "lost-lease"
    assert run.rows == []
    assert run.placed == []


@pytest.mark.parametrize("fail", ["pass", "ticket"])
def test_refused_after_two_empty_a_failed_ledger_read_sends_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fail: str,
) -> None:
    run = _Run(monkeypatch, tmp_path, fail=fail)
    assert run.sent
    assert "EMPTY-ENDINGS" in capsys.readouterr().err


def test_refused_after_two_empty_a_read_past_the_last_placement_time_is_not_judged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def slow(run: _Run) -> None:
        run.clock[0] = NOW + timedelta(seconds=60)

    run = _Run(
        monkeypatch, tmp_path, start_by=NOW + timedelta(seconds=30), meanwhile=slow
    )
    # The line is not refused: it goes back for the next run, uncounted.
    assert run.outcome == "release"
    assert run.rows == []
    assert "EMPTY-ENDINGS" in capsys.readouterr().err


@pytest.mark.parametrize(
    "setting", [None, {"endings_in_a_row": 2}, {"lookback_seconds": 129600}]
)
def test_refused_after_two_empty_is_off_until_both_settings_are_stored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    setting: dict[str, object] | None,
) -> None:
    run = _Run(monkeypatch, tmp_path, setting=setting)
    assert run.sent
    assert run.ledger.queries == []


def test_refused_after_two_empty_a_job_older_than_the_lookback_is_not_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _Run(monkeypatch, tmp_path, setting={**SETTING, "lookback_seconds": 9000})
    assert run.sent


def test_empty_endings_replay_one_empty_job_leaves_the_line_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _Run(monkeypatch, tmp_path, _job("q-old2", 2)).sent


def test_empty_endings_replay_a_job_written_twice_counts_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    once = _job("q-old2", 2)
    assert _Run(monkeypatch, tmp_path, [*once, once[1]]).sent


@pytest.mark.parametrize(
    ("outcome", "check"),
    [
        ("handed-off", "READY"),
        # A job that handed a pull request over, though its check saw no change.
        ("handed-off", "NO-CHANGE"),
        ("partial", "NO-CHANGE"),
        ("done", ""),
    ],
)
def test_empty_endings_replay_another_ending_in_between_leaves_the_line_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str, check: str
) -> None:
    between = _job("q-pr", 2.5, outcome=outcome, check=check)
    # Its brief reads and quotes the same lines, so only how it ended can send the line.
    earlier = {lane: _brief("AC1") for lane in ("q-old1", "q-pr", "q-old2")}
    run = _Run(monkeypatch, tmp_path, [*TWO_EMPTY, *between], earlier=earlier)
    assert run.sent


@pytest.mark.parametrize(
    "earlier",
    [
        {"q-old1": _brief("AC1", ac1="changed"), "q-old2": _brief("AC1")},
        # The brief of q-old1 cannot be read.
        {"q-old2": _brief("AC1")},
    ],
    ids=["changed-line", "unread-brief"],
)
def test_empty_endings_replay_a_changed_or_unread_criterion_line_leaves_it_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: dict[str, str]
) -> None:
    assert _Run(monkeypatch, tmp_path, earlier=earlier).sent


def test_empty_endings_replay_a_label_the_earlier_job_did_not_have_leaves_it_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _Run(monkeypatch, tmp_path, brief=_brief("AC1", "AC2")).sent


def test_empty_endings_replay_of_the_recorded_jobs_stops_no_delivering_job() -> None:
    """907 recorded jobs. They carry no criterion text, so every job of a ticket quotes the same lines: the replay
    takes the quoted lines as unchanged."""
    raw = RECORDED.read_bytes()
    # The bytes as they were recorded, plus the final newline the repository asks of a file.
    assert hashlib.sha256(raw.removesuffix(b"\n")).hexdigest() == RECORDED_SHA256
    recorded = json.loads(raw)
    assert recorded["columns"] == [
        "ticket",
        "criteria",
        "started_s",
        "ended_s",
        "nothing_to_change",
        "pull_request",
    ]
    jobs: list[list[Any]] = recorded["rows"]
    by_ticket: dict[int, list[list[Any]]] = {}
    for job in jobs:
        by_ticket.setdefault(job[0], []).append(job)
    quoted = {
        ticket: "\n".join(
            f"> - [ ] {label}: unchanged"
            for label in sorted({c for job in own for c in job[1]} or {"AC1"})
        )
        for ticket, own in by_ticket.items()
    }
    handler = HandlerQueueEmptyEndings()
    stopped: list[list[Any]] = []
    for job in jobs:
        ticket, labels, started = job[0], job[1], job[2]
        before = sorted(
            (other for other in by_ticket[ticket] if other[3] < started),
            key=lambda other: other[3],
            reverse=True,
        )
        endings = tuple(
            ModelJobEnding(
                lane=f"job-{index}",
                ended_at=datetime.fromtimestamp(other[3], UTC),
                outcome="done" if other[4] else "handed-off",
                rsd_check="NO-CHANGE" if other[4] else "READY",
                labels=tuple(other[1]),
                criteria=quoted[ticket],
            )
            for index, other in enumerate(before)
        )
        request = ModelEmptyEndingsRequest(
            ticket=f"OMN-{ticket}",
            labels=tuple(labels),
            criteria=quoted[ticket],
            endings=endings,
            in_a_row=2,
        )
        if handler.handle(request).refusal:
            stopped.append(job)
    assert len(jobs) == 907
    assert len(stopped) >= 50
    assert [job for job in stopped if job[5]] == []


def test_refused_after_two_empty_each_setting_has_a_row_and_is_set_on_its_own() -> None:
    contract = yaml.safe_load(SETTER_CONTRACT.read_text(encoding="utf-8"))
    rows = {
        row["key"]: row
        for row in contract["settable_settings"]
        if row["overlay_id"] == "lane_queue_empty_endings"
    }
    assert sorted(rows) == ["endings_in_a_row", "lookback_seconds"]
    for key in rows:
        ModelEmptyEndingsSettings.model_validate({key: 2})
    with pytest.raises(ValidationError):
        ModelEmptyEndingsSettings.model_validate({"endings_in_a_row": 1})
