# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A missing claim sends nothing twice, through the tick and at the instant of a crash."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import _terminal
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_last_look import (
    _claim_at,
    _starts,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
)
from tests.nodes.node_lane_fill_tick_effect.test_held_job_is_reported_until_settled import (
    _World,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import T0

pytestmark = pytest.mark.unit


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Pass:
    return _Pass(tmp_path, monkeypatch, capsys)


@pytest.mark.parametrize("claim", [False, True])
def test_missing_claim_sends_nothing_twice_when_the_claim_arrives_before_the_start_of_the_tick(
    tmp_path: Path, claim: bool
) -> None:
    world = _World(tmp_path, answers=True)
    world.run(0)
    stamp = (T0 + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    failed = {
        "row_type": "STATUS",
        "row_lane": "q-1",
        "raw_row": f"{stamp} | STATUS | lane=q-1 | status=no-host | host=none | exit=75",
    }
    world.rows.write_text(json.dumps([failed]), encoding="utf-8")
    world.run(1200)
    world.run(1800)
    assert (world.lab.queue.row("q-1") or {})["second"]["ground"] == "failed"
    assert world.lab.sent.count("q-1") == 1
    if claim:
        at = world.now + timedelta(seconds=1)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        world.rows.write_text(
            json.dumps(
                [
                    failed,
                    {
                        "row_type": "CLAIM",
                        "row_lane": "q-1",
                        "raw_row": f"{stamp} | CLAIM | lane=q-1 | run=r1",
                    },
                ]
            ),
            encoding="utf-8",
        )
    world.run(2400)
    assert world.lab.sent.count("q-1") == (1 if claim else 2), (
        "a claim read at the last look stops the start of the tick"
    )


@pytest.mark.parametrize("outcome", ["failed", "partial"])
def test_missing_claim_sends_nothing_twice_keeps_a_job_started_when_its_claim_carries_the_second_of_its_crash(
    world: _Pass, outcome: str
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    at = sent_at + timedelta(seconds=60)
    world.reader.rows = [_terminal(at, outcome)]
    world.run(0)
    world.reader.rows.append(_claim_at(at))
    for _ in range(5):
        world.run()
    row = world.row("q-a")
    assert _starts(world) == 0
    assert row["start"] == "started", (
        "a claim in the second of the crash leaves the job started, not put back"
    )
