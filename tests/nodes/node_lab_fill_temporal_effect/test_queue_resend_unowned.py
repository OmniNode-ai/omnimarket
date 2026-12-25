# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27882: a placed line whose lane ended unfinished is sent again whichever path placed it.

``queue-resend-unowned`` reads the lanes of the claim lookback, the caller's placed lines, and prints each line the store
does not hold whose lane ended partial or needs-pr-open with no later CLAIM, once, with the store's own end paragraph.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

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

pytestmark = pytest.mark.unit

#: The read of the ticket's measurement: the recorded TERMINAL is inside the 3 hour claim lookback.
NOW = datetime(2026, 12, 18, 11, 55, tzinfo=UTC)
#: A placed brief the queue's intake admits: a named criterion, quoted with its falsifier.
BRIEF = (
    "fix it\nproves: AC1\nticket-criteria: OMN-27859\n"
    "> - [ ] AC1: the verb prints a line -- falsifier: uv run pytest tests/test_x.py -q\n"
    "Read at: 2026-12-18T08:50:00Z"
)
END_MARK = lane_queue.END_MARK

#: The rows of lane q-5wdevbusticket-0130c as the ledger holds them (the cells of its TERMINAL are cut after the outcome text).
RECORDED_CLAIM = (
    "2026-12-18T09:03:37Z | CLAIM | lane=q-5wdevbusticket-0130c | ticket=OMN-27859 | "
    "actor=script:onex-remote-lane | "
    "run=rlane-q-5wdevbusticket-0130c-95a915 | remote lane via onex-remote-lane"
)
RECORDED_TERMINAL = (
    "2026-12-18T09:18:49Z | TERMINAL | lane=q-5wdevbusticket-0130c | ticket=OMN-27859 | "
    "friction=none | closes-CLAIM=2026-12-18T09:03:37Z | outcome=partial | "
    "run=rlane-q-5wdevbusticket-0130c-95a915 | remote lane ended status=done engine_rc=0"
)


def _row(kind: str, raw: str) -> dict[str, str]:
    lane = raw.split("lane=", 1)[1].split(" | ", 1)[0]
    return {"row_type": kind, "row_lane": lane, "raw_row": raw}


def _stamped(stamp: str, kind: str, lane: str, cells: str = "") -> dict[str, str]:
    return _row(kind, f"{stamp} | {kind} | lane={lane} | ticket=OMN-1 | {cells}")


def _reader(tmp_path: Path, rows: list[dict[str, str]]) -> str:
    """A ledger reader that answers each window with the rows stamped inside it, as the real read does."""
    reader = tmp_path / "reader.py"
    reader.write_text(
        "import json, sys\n"
        "query = json.load(sys.stdin)\n"
        f"rows = {rows!r}\n"
        "kept = [r for r in rows if query['since'] <= r['raw_row'].split(' | ')[0] < query['until']]\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': kept}))\n"
    )
    return f"{sys.executable} {reader}"


def _placed(lane: str, brief: str = BRIEF) -> str:
    return "\t".join(
        (lane, "OMN-27859", "omnimarket", "lab", "-", brief.replace("\n", "\\n"), "")
    )


def _resend(
    tmp_path: Path,
    rows: list[dict[str, str]],
    lines: list[str],
    store: InMemoryFloorStateStore | None = None,
) -> list[str]:
    store = store or InMemoryFloorStateStore()
    config = fill.load_queue_config(str(tmp_path))
    env = {config["lane_rows"]["command_env"]: _reader(tmp_path, rows)}
    placed = tmp_path / "sent.tsv"
    placed.write_text("\n".join(lines) + "\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    args = parser.parse_args(
        [
            "queue-resend-unowned",
            "--file",
            str(placed),
            "--registry-root",
            str(tmp_path),
        ]
    )
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: NOW, lease_ttl_seconds=600
    )
    out = fill._answer(args, config, queue, env, lambda: NOW)
    return [line for line in out.splitlines() if line]


def test_resend_unowned_partial_end_sends_once(tmp_path: Path) -> None:
    lane = "q-partial"
    rows = [
        _stamped("2026-12-18T10:00:00Z", "CLAIM", lane),
        _stamped(
            "2026-12-18T10:20:00Z",
            "TERMINAL",
            lane,
            "outcome=partial | pr=omnimarket#9",
        ),
    ]
    line = _placed(lane)
    sent = _resend(tmp_path, rows, [line, line])
    assert len(sent) == 1
    resent = lane_queue.parse_line(sent[0])
    assert resent.lane == lane
    assert resent.brief.startswith(BRIEF)
    assert f"\n\n{END_MARK}: pr: omnimarket#9\n" in resent.brief
    assert resent.pr == "omnimarket#9"
    # The paragraph is the stored path's own: the same function writes both.
    note = {"pr": "omnimarket#9"}
    assert resent.brief == lane_queue.end_brief(lane_queue.parse_line(line).brief, note)


def test_resend_unowned_leaves_owned_finished_and_resent_lanes(tmp_path: Path) -> None:
    rows: list[dict[str, str]] = []
    for lane in (
        "q-stored",
        "q-done",
        "q-handed",
        "q-blocked",
        "q-reclaimed",
        "q-two",
        "q-died",
        "q-open",
    ):
        rows.append(_stamped("2026-12-18T10:00:00Z", "CLAIM", lane))
    rows += [
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-stored", "outcome=partial"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-done", "outcome=done"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-handed", "outcome=handed-off"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-blocked", "outcome=blocked"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-reclaimed", "outcome=partial"),
        _stamped("2026-12-18T10:30:00Z", "CLAIM", "q-reclaimed"),
        _stamped("2026-12-18T09:00:00Z", "CLAIM", "q-two"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-two", "outcome=needs-pr-open"),
        # The store's own path also re-sends ``died``; this verb takes partial and needs-pr-open only.
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-died", "outcome=died"),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", "q-open", "outcome=partial"),
    ]
    lanes = [
        "q-stored",
        "q-done",
        "q-handed",
        "q-blocked",
        "q-reclaimed",
        "q-two",
        "q-died",
        "q-open",
    ]
    store = InMemoryFloorStateStore()
    HandlerFloorFillWorkQueue(
        store=store, now=lambda: NOW, lease_ttl_seconds=600
    ).enqueue_documents({"q-stored": _placed("q-stored")})
    before = json.dumps(sorted(store.__dict__.items(), key=str), default=str)
    sent = _resend(tmp_path, rows, [_placed(lane) for lane in lanes], store)
    # q-open is the control: without it an empty answer would also pass when every line is refused.
    assert [lane_queue.parse_line(line).lane for line in sent] == ["q-open"]
    # A lane the store holds is the store's; the read left the store as it found it.
    assert json.dumps(sorted(store.__dict__.items(), key=str), default=str) == before


def test_resend_unowned_recorded_lane_rows(tmp_path: Path) -> None:
    """The recorded CLAIM and TERMINAL rows of q-5wdevbusticket-0130c, read through the lane_rows read itself."""
    rows = [_row("CLAIM", RECORDED_CLAIM), _row("TERMINAL", RECORDED_TERMINAL)]
    config = fill.load_queue_config(str(tmp_path))
    env = {config["lane_rows"]["command_env"]: _reader(tmp_path, rows)}
    lane = "q-5wdevbusticket-0130c"
    seen = fill.lane_rows(
        config["lane_rows"],
        datetime(2026, 12, 18, 8, 55, tzinfo=UTC),
        datetime(2026, 12, 18, 11, 56, tzinfo=UTC),
        env,
    )
    assert seen.why[lane] == "ended-partial"
    assert seen.claim_count[lane] == 1
    sent = _resend(tmp_path, rows, [_placed(lane)])
    assert len(sent) == 1
    assert f"{END_MARK}: row: " in lane_queue.parse_line(sent[0]).brief
    assert "outcome=partial" in lane_queue.parse_line(sent[0]).brief


def test_resend_unowned_names_a_line_intake_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A line the queue would refuse at load is not printed (it would refuse the caller's whole file) and is named."""
    lane = "q-unfit"
    rows = [
        _stamped("2026-12-18T10:00:00Z", "CLAIM", lane),
        _stamped("2026-12-18T10:20:00Z", "TERMINAL", lane, "outcome=partial"),
    ]
    assert _resend(tmp_path, rows, [_placed(lane, "fix it")]) == []
    assert f"resend-unowned SKIPPED {lane}" in capsys.readouterr().err
