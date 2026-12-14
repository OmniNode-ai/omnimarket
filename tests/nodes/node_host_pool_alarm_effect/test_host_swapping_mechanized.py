"""A paging lab host is drained in code and escalated only when two clean reads do not return (OMN-27121).

The friction replay scenario replays the recorded rows of 2026-11-20 (the fixture OMN-27075 recorded) through the host pool
alarm. Falsifier: ``uv run pytest tests -q -k host_swapping_mechanized``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from omnimarket.models.model_host_pool_reading import (
    ModelHostPoolReading,
    ModelMemoryHolder,
)
from omnimarket.nodes.node_host_pool_alarm_effect.container.container_host_pool_alarm_effect import (
    create_node_host_pool_alarm_effect,
)
from omnimarket.nodes.node_host_pool_alarm_effect.handler import drain_plan
from omnimarket.nodes.node_host_pool_alarm_effect.models import (
    ESCALATE_AFTER,
    ModelHostPoolAlarmRequest,
)

FIXTURE = Path(__file__).parent / "fixtures" / "host_swapping_rows_2026_11_20.json"
RECORDED = json.loads(FIXTURE.read_text())
HOST = RECORDED["host"]
NOW = datetime(2026, 11, 20, 16, 0, 0, tzinfo=UTC)
STACK = ModelMemoryHolder("lab-stack", "stack-abc", 9000.0)
WORKER = ModelMemoryHolder("lane-worker", "claude", 4000.0)
OTHER = ModelMemoryHolder("other", "postgres", 2000.0)
CLEAN = {"swap_in_kb_s": 0.0, "swap_used_frac": 0.02, "mem_psi_avg60": 0.0}


def reading(row: dict | None = None, holders=(), **cells) -> ModelHostPoolReading:
    row = {k: v for k, v in (row or {}).items() if k != "at"}
    return ModelHostPoolReading(
        RECORDED["host"],
        RECORDED["lane_cap"],
        None,
        **{**row, **cells},
        mem_holders=tuple(holders),
    )


def tick(tmp_path: Path, rd: ModelHostPoolReading, minutes: int):
    return create_node_host_pool_alarm_effect().handle(
        ModelHostPoolAlarmRequest(
            [rd],
            NOW + timedelta(minutes=minutes),
            tmp_path / "state",
            tmp_path / "queue",
            True,
            plugin_repo="plugin-repo-a",
        )
    )


def queued(tmp_path: Path) -> list[dict]:
    path = tmp_path / "queue" / "exception-queue.jsonl"
    return (
        [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    )


def test_host_swapping_mechanized_drain_plan_names_the_holder_and_its_declared_release_path():
    plan = drain_plan(reading(RECORDED["rows"][0], holders=[OTHER, WORKER, STACK]))
    # largest releasable holder first; a lane worker is left to finish, an unowned process is never touched
    assert [(d.holder, d.path) for d in plan] == [
        ("stack-abc", "node_lab_stack_reaper_effect")
    ]
    assert drain_plan(reading(RECORDED["rows"][0], holders=[OTHER, WORKER])) == []
    assert drain_plan(reading(RECORDED["rows"][0])) == []


def test_host_swapping_mechanized_alarm_carries_the_drain_request_once(tmp_path):
    first = tick(tmp_path, reading(RECORDED["rows"][0], holders=[STACK]), 0)
    assert [d.holder for d in first.drains] == ["stack-abc"]
    again = tick(tmp_path, reading(RECORDED["rows"][1], holders=[STACK]), 5)
    assert [f[1] for f in first.found] == [
        f"host-swapping:{HOST}",
        f"host-swapping-drain:{HOST}",
    ]
    assert "node_lab_stack_reaper_effect" in first.found[1][2]
    assert again.drains == []  # already requested this episode
    assert queued(tmp_path) == []


def test_host_swapping_mechanized_replay_queues_one_row_only_when_clean_reads_do_not_return(
    tmp_path,
):
    # the recorded rows, five minutes apart: inside the window nothing is queued
    for i, row in enumerate(RECORDED["rows"]):
        tick(tmp_path, reading(row), i * 5)
    assert queued(tmp_path) == []
    # still paging past the window: exactly one decision row, however many ticks follow
    late = int(ESCALATE_AFTER.total_seconds() // 60) + 5
    tick(tmp_path, reading(RECORDED["rows"][1]), late)
    tick(tmp_path, reading(RECORDED["rows"][1]), late + 5)
    rows = queued(tmp_path)
    assert [(r["cls"], r["key"]) for r in rows] == [("host-swapping", HOST)]
    assert rows[0]["decision"] is True
    # two clean reads end the episode and resolve the row
    tick(tmp_path, reading(**CLEAN), late + 10)
    out = tick(tmp_path, reading(**CLEAN), late + 15)
    assert out.silenced == frozenset()
    rows = queued(tmp_path)
    assert [r["resolves"] for r in rows if "resolves" in r] == [rows[0]["id"]]


def test_host_swapping_mechanized_replay_that_recovers_inside_the_window_never_queues(
    tmp_path,
):
    for i, row in enumerate(RECORDED["rows"]):
        tick(tmp_path, reading(row), i * 5)
    tick(tmp_path, reading(**CLEAN), 25)
    tick(tmp_path, reading(**CLEAN), 30)
    late = int(ESCALATE_AFTER.total_seconds() // 60) + 60
    assert tick(tmp_path, reading(**CLEAN), late).found == []
    assert queued(tmp_path) == []
