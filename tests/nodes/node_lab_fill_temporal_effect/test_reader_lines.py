# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A finished draft gets one second-reader line per head, and a pass places reading before writing of one priority."""

from __future__ import annotations

import json
from collections.abc import Callable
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
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.finished_draft_reader_lines import (
    BEFORE_ACCEPTANCE,
    finished_draft_reader_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_reader_lines import (
    ModelFinishedDraft,
    ModelReaderLinesRequest,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _reader,
    _row,
    _run,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
HEAD = "a" * 40
NEW_HEAD = "b" * 40
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


def _draft(
    head: str = HEAD,
    pr: str = "omnimarket#7",
    *,
    lane: str = "q-writer",
    ended_at: datetime = T0,
) -> ModelFinishedDraft:
    return ModelFinishedDraft(
        lane=lane, ended_at=ended_at, ticket="OMN-7", pr=pr, head=head
    )


def _request(*drafts: ModelFinishedDraft) -> ModelReaderLinesRequest:
    return ModelReaderLinesRequest(drafts=drafts, read_at=T0, line_host="lab")


def _queue() -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )


def test_the_line_names_the_change_and_carries_the_order_before_acceptance() -> None:
    (line,) = finished_draft_reader_lines(
        _request(_draft()), is_draft=lambda _pr: True
    ).lines
    parsed = lane_queue.parse_line(line.raw)
    assert (parsed.lane, parsed.pr) == ("reader-omnimarket-7-aaaaaaaa", "omnimarket#7")
    assert HEAD in parsed.brief
    assert BEFORE_ACCEPTANCE in parsed.brief
    for words in (
        "clean container",
        "present dev without pushing",
        "every lint-group command, tests/ci and tests/contracts",
        "dev alone also shows",
        "refuse on any other red",
    ):
        assert words in parsed.brief


def test_a_change_that_is_not_a_draft_gets_no_line() -> None:
    result = finished_draft_reader_lines(_request(_draft()), is_draft=lambda _pr: False)
    assert result.lines == ()


def _load(
    monkeypatch: pytest.MonkeyPatch, queue: HandlerFloorFillWorkQueue
) -> Callable[..., dict[str, Any]]:
    """``queue_reader_lines`` with the load's own parse and store, without its ledger and clone reads."""

    def load_text(
        config: object,
        into: HandlerFloorFillWorkQueue,
        env: object,
        now: object,
        text: str,
    ) -> tuple[dict[str, Any], tuple[()]]:
        lines = lane_queue.read_lines(text)
        into.enqueue_documents(lines)
        return {"stored_names": list(lines), "refused_names": []}, ()

    monkeypatch.setattr(runtime_lane_queue_fill, "load_text", load_text)

    def run(*drafts: ModelFinishedDraft, draft: bool = True) -> dict[str, Any]:
        return runtime_lane_queue_fill.queue_reader_lines(
            {"reader_lines": {"line_host": "lab"}},
            queue,
            {},
            lambda: T0,
            drafts,
            lambda _pr: draft,
        )

    return run


def test_one_line_per_head_however_often_the_close_out_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _queue()
    run = _load(monkeypatch, queue)
    assert run(_draft())["stored_names"] == ["reader-omnimarket-7-aaaaaaaa"]
    assert run(_draft())["stored_names"] == []
    assert run(_draft(head=HEAD[:12]))["stored_names"] == []
    assert run(_draft(head=NEW_HEAD))["stored_names"] == [
        "reader-omnimarket-7-bbbbbbbb"
    ]
    assert len(queue.documents()) == 2


def test_a_change_not_yet_seen_as_a_draft_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _load(monkeypatch, _queue())
    assert run(_draft(), draft=False)["stored_names"] == []
    assert run(_draft())["stored_names"] == ["reader-omnimarket-7-aaaaaaaa"]


def test_a_reader_s_own_close_out_queues_no_further_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _queue()
    queue.enqueue_documents(
        lane_queue.read_lines(
            _line("q-rd", 7, kind="analysis")
            + _line(
                "q-rd2", 7, pr="omnimarket#7", mark="\\nsecond-lane-pr=omnimarket#7"
            )
        )
    )
    run = _load(monkeypatch, queue)
    assert run(_draft(lane="q-rd"), _draft(lane="q-rd2"))["stored_names"] == []
    # A writer's draft is not lost behind a newer reader close-out of the same pull request.
    assert run(
        _draft(lane="q-writer", ended_at=T0 - timedelta(minutes=1)),
        _draft(lane="q-rd"),
    )["stored_names"] == ["reader-omnimarket-7-aaaaaaaa"]


def _terminal(cells: str, *, lane: str = "q-writer") -> dict[str, str]:
    return {
        "row_type": "TERMINAL",
        "row_lane": lane,
        "raw_row": f"2026-12-27T15:00:00Z | TERMINAL | lane={lane} | {cells}",
    }


def test_a_done_terminal_is_a_finished_draft_whatever_its_arm() -> None:
    done = (
        "ticket=OMN-7 | arm=control | outcome=done | "
        f"pr=OmniNode-ai/omnimarket#7 | head={HEAD}"
    )
    rows = [
        _terminal(done, lane="q-control"),
        _terminal(
            done.replace("arm=control", "arm=rsd | rsd-handover=READY"), lane="q-rsd"
        ),
        _terminal(
            done.replace("outcome=done", "outcome=done | rsd-handover=NOT-READY")
        ),
        _terminal(done.replace("outcome=done", "outcome=blocked")),
        _terminal(done.replace(f"head={HEAD}", "head=-")),
    ]
    digest = runtime_lane_queue_fill._digest(rows, "remote")
    assert digest["finished_drafts"] == [
        ["q-control", "2026-12-27T15:00:00Z", "OMN-7", "omnimarket#7", HEAD],
        ["q-rsd", "2026-12-27T15:00:00Z", "OMN-7", "omnimarket#7", HEAD],
    ]


def test_the_plan_pass_queues_a_reader_for_a_finished_draft(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = runtime_lane_queue_fill.load_queue_config(str(tmp_path))["lane_rows"]
    rows = [
        _row(
            "TERMINAL",
            "q-writer",
            "ticket=OMN-7 | outcome=done | arm=control | "
            f"pr=OmniNode-ai/omnimarket#7 | head={HEAD}",
        )
    ]
    environ = {
        cfg["command_env"]: _reader(tmp_path, rows, truncated=False),
        runtime_lane_queue_fill.ENV_STEP_KEY: "run-1/plan",
    }
    store = InMemoryFloorStateStore()
    settings = tmp_path / "settings.json"
    settings.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=2,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    root = ["--registry-root", str(tmp_path)]
    assert _run(["queue-settings", "--file", str(settings), *root], store, {}) == 0
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "drafts_from_config",
        lambda _config: lambda _pr: True,
    )
    capsys.readouterr()
    assert _run(["queue-plan", *root], store, environ) == 0
    plan = json.loads(capsys.readouterr().out)
    assert "reader-omnimarket-7-aaaaaaaa" in plan["take"]


def _line(
    lane: str, ticket: int, kind: str = "code", mark: str = "", *, pr: str = "-"
) -> str:
    brief = (
        f"kind: {kind}{mark}\\nticket-criteria: OMN-{ticket}\\n"
        "> AC1: c -- falsifier: pytest tests/x.py\\nproves: AC1"
    )
    return f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t{pr}\t{brief}\tsonnet\n"


def _take(text: str, room: int) -> tuple[str, ...]:
    queue = _queue()
    queue.enqueue_documents(lane_queue.read_lines(text))
    return lane_queue.plan_tick(
        queue, placer="run-1", room=room, claimed=set(), now=T0, bounds=BOUNDS
    ).take


def test_a_reading_line_goes_before_writer_lines_of_the_same_priority() -> None:
    text = (
        _line("q-write", 1)
        + _line("q-write-2", 2)
        + _line("q-read", 3, kind="analysis")
        + _line("q-write-p0", 4, mark="\\npriority: P0")
        + _line("q-read-p0", 5, kind="analysis", mark="\\npriority: P0")
    )
    assert _take(text, room=5) == (
        "q-read-p0",
        "q-write-p0",
        "q-read",
        "q-write",
        "q-write-2",
    )
    assert _take(text, room=3) == ("q-read-p0", "q-write-p0", "q-read")


def test_a_reading_goes_before_a_writer_line_whose_lease_the_placer_holds() -> None:
    queue = _queue()
    queue.enqueue_documents(
        lane_queue.read_lines(_line("q-write", 1) + _line("q-read", 2, kind="analysis"))
    )
    assert queue.lease("q-write", "run-1")
    plan = lane_queue.plan_tick(
        queue, placer="run-1", room=5, claimed=set(), now=T0, bounds=BOUNDS
    )
    assert plan.take == ("q-read", "q-write")
