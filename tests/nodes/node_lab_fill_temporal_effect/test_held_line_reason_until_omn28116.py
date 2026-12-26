# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A held line carries why it is held and when the hold ends, and is leased after that time (OMN-28116 AC25).

``queue-load --held`` stored a row holding only the state, so nothing named the line again and only a hand
``queue-activate`` cleared it.
"""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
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

pytestmark = pytest.mark.unit

LANE = "q-held"
WHY = "waits for the rollout window"
LINE = (
    "\t".join(
        (
            LANE,
            "OMN-1",
            "omnimarket",
            "lab",
            "-",
            f"go on\\nkind: analysis\\nRead at: {datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
            "sonnet",
        )
    )
    + "\n"
)


def _run(
    tmp_path: Path, store: InMemoryFloorStateStore, *argv: str
) -> tuple[int, str, str]:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    args = parser.parse_args([*argv, "--registry-root", str(tmp_path)])
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fill.run_verb(args, store=store, environ={})
    return code, out.getvalue(), err.getvalue()


def _load(
    tmp_path: Path, store: InMemoryFloorStateStore, *extra: str
) -> tuple[int, str, str]:
    source = tmp_path / "queue.tsv"
    source.write_text(LINE, encoding="utf-8")
    return _run(tmp_path, store, "queue-load", "--file", str(source), *extra)


def _queue(
    store: InMemoryFloorStateStore, at: datetime | None = None
) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: at or datetime.now(UTC), lease_ttl_seconds=600
    )


@pytest.mark.parametrize(
    "extra",
    [
        ("--held",),
        ("--held", "--reason", WHY),
        ("--held", "--until", "2099-01-01T00:00:00Z"),
        ("--held", "--reason", " ", "--until", "2099-01-01T00:00:00Z"),
        ("--held", "--reason", WHY, "--until", "2099-01-01T00:00:00"),
        ("--held", "--reason", WHY, "--until", "tomorrow"),
        ("--reason", WHY),
        ("--until", "2099-01-01T00:00:00Z"),
    ],
)
def test_a_hold_without_a_reason_and_an_end_is_refused_and_stores_nothing(
    tmp_path: Path, extra: tuple[str, ...]
) -> None:
    store = InMemoryFloorStateStore()
    code, _, err = _load(tmp_path, store, *extra)
    assert code == fill.EXIT_LINE_REFUSED
    assert "REFUSED" in err
    assert _queue(store).rows() == {}


def test_queue_read_prints_the_reason_and_the_end_of_a_hold(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    code, _, err = _load(
        tmp_path,
        store,
        "--held",
        "--reason",
        WHY,
        "--until",
        "2099-01-01T02:00:00+02:00",
    )
    assert code == 0, err
    code, out, _ = _run(tmp_path, store, "queue-read", "--reasons")
    answer = json.loads(out)
    assert code == 0
    assert answer["counts"] == {"held": 1}
    assert answer["reasons"] == {LANE: f"held: {WHY} (until 2099-01-01T00:00:00+00:00)"}


def test_a_hold_is_leased_once_its_time_has_passed_with_no_hand_step() -> None:
    store = InMemoryFloorStateStore()
    start = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    end = start + timedelta(hours=1)
    _queue(store, start).enqueue_documents(
        {LANE: "work"}, held=True, hold_reason=WHY, held_until=end
    )

    before = _queue(store, end - timedelta(seconds=1))
    assert before.pending() == ()
    assert not before.lease(LANE, "run-1")

    after = _queue(store, end)
    assert after.counts() == {"queued": 1}
    assert after.pending() == (LANE,)
    assert after.lease(LANE, "run-1")
    assert after.counts() == {"leased": 1}


def test_loading_a_held_line_again_replaces_its_reason_and_end(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    _queue(store).enqueue_documents({"other": "o"})
    store.compare_and_set("workqueue:lease:" + LANE, 0, 1, '{"state": "held"}')
    code, _, err = _load(
        tmp_path,
        store,
        "--held",
        "--reason",
        WHY,
        "--until",
        "2099-01-01T00:00:00Z",
    )
    assert code == 0, err
    assert _queue(store).row(LANE) == {
        "state": "held",
        "reason": WHY,
        "held_until": "2099-01-01T00:00:00+00:00",
    }
