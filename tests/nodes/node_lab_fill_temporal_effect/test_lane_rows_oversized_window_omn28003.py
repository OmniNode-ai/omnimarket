# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger window larger than the reader answers does not stop the fill (OMN-28003 AC9).

The fake reader below answers as the ledger node does: both window bounds inclusive, ``kinds``, ``term``, ``page_size``
and ``cursor`` honoured, an answer over its byte bound refused with the CLI's own error line, and a page read over its
row bound refused the same way.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

T0 = datetime(2026, 12, 23, 11, 0, tzinfo=UTC)
UNTIL = T0 + timedelta(minutes=10)
BURST = T0 + timedelta(minutes=7, seconds=57)

_READER = """
import json, sys
rows = json.load(open({rows!r}))
bound, row_bound = {bound}, {row_bound}
q = json.load(sys.stdin)
open({log!r}, "a").write(json.dumps(q) + "\\n")
def refuse(why):
    sys.exit("Error: Work-ledger read refused (WorkLedgerQueryError): Ledger node refused the request: " + why)
found = [
    r for r in rows
    if r["row_type"] in q["kinds"]
    and q["since"] <= r["row_timestamp"] <= q["until"]
    and q.get("term", "") in r["raw_row"]
]
if "page_size" in q and len(found) > row_bound:
    refuse(f"the read would take over {{row_bound}} rows from the store")
start = int(q.get("cursor") or 0)
page = found[start:start + q["page_size"]] if "page_size" in q else found
more = start + len(page) < len(found) and "page_size" in q
answer = {{
    "status": "ok", "truncated": False, "rows": page, "matched": len(found),
    "next_cursor": str(start + len(page)) if more else None,
}}
size = len(json.dumps(answer))
if size > bound:
    offered = max(1, int(len(page) * bound / size * 0.8))
    refuse(f"the rows answer would be {{size}} bytes against the bound of {{bound}} bytes, so it was not sent; "
           f"set limit={{offered}} (the newest rows are answered). Repeating this request refuses again.")
print(json.dumps(answer))
"""


def _row(kind: str, lane: str, at: datetime, *cells: str) -> dict[str, str]:
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "row_type": kind,
        "row_lane": lane,
        "row_timestamp": stamp,
        "raw_row": " | ".join([stamp, kind, f"lane={lane}", *cells]),
    }


def _config(tmp_path: Path) -> dict[str, Any]:
    return dict(
        fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    )


def _read(
    tmp_path: Path,
    rows: list[dict[str, str]],
    *,
    bound: int = 20_000,
    row_bound: int = 50_000,
) -> tuple[fill.ModelLaneRows, list[dict[str, Any]]]:
    cfg = _config(tmp_path)
    data, log, reader = (tmp_path / name for name in ("rows.json", "log", "reader.py"))
    data.write_text(json.dumps(rows))
    reader.write_text(
        _READER.format(rows=str(data), log=str(log), bound=bound, row_bound=row_bound)
    )
    environ = {cfg["command_env"]: f"{sys.executable} {reader}"}
    lanes = fill.lane_rows(cfg, T0, UNTIL, environ)
    return lanes, [json.loads(line) for line in log.read_text().splitlines()]


def _lane_history(cfg: dict[str, Any]) -> list[dict[str, str]]:
    remote = cfg["remote_lane_cell"]
    return [
        _row("CLAIM", "q-live", T0 + timedelta(minutes=1), remote),
        _row("CLAIM", "q-done", T0 + timedelta(minutes=2), remote),
        _row("TERMINAL", "q-done", T0 + timedelta(minutes=3), "outcome=done"),
        _row(
            "STATUS",
            "q-wait",
            T0 + timedelta(minutes=4),
            "status=no-host",
            "reason=PARITY-FAILED",
        ),
    ]


def test_a_burst_of_one_writer_s_status_rows_does_not_refuse_the_pass(
    tmp_path: Path,
) -> None:
    """2026-12-23 11:07:57Z: 1456 rows of one batch in one second made the 11:00Z window 2316007 bytes."""
    burst = [
        _row("STATUS", "prove-running", BURST, "result=blocked", "x" * 200, f"n={n}")
        for n in range(400)
    ]
    lanes, asked = _read(tmp_path, _lane_history(_config(tmp_path)) + burst)

    assert lanes.claimed == {"q-live", "q-done"}
    assert lanes.running == {"q-live"}
    assert lanes.no_host == {"q-wait": "PARITY-FAILED"}
    apart = [q for q in asked if q["kinds"] == ["CLAIM", "TERMINAL"]]
    status = [q for q in asked if q["kinds"] == ["STATUS"]]
    assert len(apart) == 1
    # The burst carries no status= cell, which is all the plan reads from a STATUS row, so it is never asked for.
    assert [q["term"] for q in status] == [" | status="]


def test_status_rows_the_plan_reads_are_paged_whole_when_they_pass_the_bound(
    tmp_path: Path,
) -> None:
    burst = [
        _row("STATUS", f"q-{n:03}", BURST, "status=refused", "exit=75", "x" * 200)
        for n in range(300)
    ]
    lanes, asked = _read(tmp_path, _lane_history(_config(tmp_path)) + burst)

    assert set(lanes.host_state) == {f"q-{n:03}" for n in range(300)}
    assert lanes.running == {"q-live"}
    pages = [q for q in asked if q["kinds"] == ["STATUS"]]
    assert any("cursor" in q for q in pages)


def test_a_status_read_over_the_row_bound_halves_the_time_range(
    tmp_path: Path,
) -> None:
    spread = [
        _row(
            "STATUS",
            f"q-{n:03}",
            T0 + timedelta(seconds=n * 6),
            "status=refused",
            "exit=75",
            "x" * 200,
        )
        for n in range(100)
    ]
    lanes, _ = _read(tmp_path, _lane_history(_config(tmp_path)) + spread, row_bound=30)

    assert set(lanes.host_state) == {f"q-{n:03}" for n in range(100)}


def test_a_second_too_large_to_read_keeps_the_rest_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    huge = _row("STATUS", "q-huge", BURST, "status=refused", "exit=75", "x" * 30_000)
    lanes, _ = _read(tmp_path, [*_lane_history(_config(tmp_path)), huge])

    assert lanes.claimed == {"q-live", "q-done"}
    assert lanes.running == {"q-live"}
    assert lanes.no_host == {"q-wait": "PARITY-FAILED"}
    assert "q-huge" not in lanes.host_state
    assert "STATUS rows of 2026-12-23T11:07:57Z not read" in capsys.readouterr().err


def test_claim_and_terminal_rows_too_large_to_read_still_refuse_the_pass(
    tmp_path: Path,
) -> None:
    claims = [
        _row("CLAIM", f"q-{n}", T0 + timedelta(minutes=5), "x" * 200)
        for n in range(200)
    ]
    with pytest.raises(fill.LaneQueueInputError, match="refused"):
        _read(tmp_path, claims)
