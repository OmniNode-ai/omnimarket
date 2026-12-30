"""A paging lab host is held out of placement in code until two clean reads, with no operator ruling (OMN-27075).

The rows are the throughput tick's own reads of 2026-11-20 that the exception queue held as host-swapping decision rows.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.model_host_pool_reading import ModelHostPoolReading
from omnimarket.nodes.node_host_pool_alarm_effect.container.container_host_pool_alarm_effect import (
    create_node_host_pool_alarm_effect,
)
from omnimarket.nodes.node_host_pool_alarm_effect.handler import swap_reasons
from omnimarket.nodes.node_host_pool_alarm_effect.models import (
    ModelHostPoolAlarmRequest,
)

FIXTURE = Path(__file__).parent / "fixtures" / "host_swapping_rows_2026_11_20.json"
RECORDED = json.loads(FIXTURE.read_text())
HOST = RECORDED["host"]
NOW = datetime(2026, 11, 20, 16, 0, 0, tzinfo=UTC)


def reading(row: dict | None = None, **cells) -> ModelHostPoolReading:
    row = {k: v for k, v in (row or {}).items() if k != "at"}
    return ModelHostPoolReading(
        RECORDED["host"], RECORDED["lane_cap"], None, **{**row, **cells}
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


@pytest.mark.parametrize("row", RECORDED["rows"])
def test_host_swapping_detector_classifies_each_recorded_paging_row(row):
    reasons = swap_reasons(reading(row))
    assert reasons
    assert reasons[0].startswith("swap-in")


def test_host_swapping_detector_leaves_a_row_with_low_memory_pressure_alone():
    # swap-in over the bar but no swap in use and no memory PSI: CPU or cache churn, not paging
    row = {**RECORDED["rows"][0], "swap_used_frac": 0.0, "mem_psi_avg60": 0.0}
    assert swap_reasons(reading(row)) == []
    assert swap_reasons(reading(row, swap_used_frac=None, mem_psi_avg60=None)) == []


def test_host_swapping_actor_holds_the_slots_until_two_clean_reads_with_no_ruling(
    tmp_path,
):
    paging = tick(tmp_path, reading(RECORDED["rows"][0]), 0)
    assert paging.silenced == {"h201"}
    assert [f[1] for f in paging.found] == ["host-swapping:h201"]
    clean = reading(swap_in_kb_s=0.0, swap_used_frac=0.02, mem_psi_avg60=0.0)
    first = tick(tmp_path, clean, 5)
    assert first.silenced == {"h201"}  # one clean read: still taken
    assert "read clean 1 of 2" in first.found[0][2]
    second = tick(tmp_path, clean, 10)
    assert second.silenced == frozenset()
    assert second.found == []
    assert queued(tmp_path) == []  # no row ever waited on an operator


def test_host_swapping_replay_of_the_recorded_rows_queues_nothing_and_a_host_that_keeps_paging_stays_held(
    tmp_path,
):
    for i, row in enumerate(RECORDED["rows"]):
        out = tick(tmp_path, reading(row), i * 5)
        assert out.silenced == {"h201"}
    assert queued(tmp_path) == []  # inside the escalation window (OMN-27121)
    # control: the host keeps paging between clean reads, so the episode never ends
    clean = reading(swap_in_kb_s=0.0, swap_used_frac=0.02, mem_psi_avg60=0.0)
    tick(tmp_path, clean, 20)
    assert tick(tmp_path, reading(RECORDED["rows"][1]), 25).silenced == {HOST}
    assert tick(tmp_path, clean, 30).silenced == {HOST}  # clean streak restarted
    assert tick(tmp_path, clean, 35).silenced == frozenset()
