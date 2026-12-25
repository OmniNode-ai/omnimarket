# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC12 (OMN-28003): the backfill cannot end placement, each stage is written as it happens, memory bounds placement.

The pass runs through ``main`` with the fakes of ``test_floor_backfill``. The floor step's process is real: it is started
and limited as the CronJob starts it, with a command that outgrows its limit in place of the step.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process import (
    ModelFloorProcessSettings,
    isolated_floor_keeper,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_pass_memory import (
    ModelPassMemorySettings,
    runners_that_fit,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    T0,
    _issue,
    _Lab,
)

pytestmark = pytest.mark.unit

MIB = 1024 * 1024
#: Two lines the brief check accepts, waiting in the queue.
QUEUED = "".join(
    f"q-{n}\tOMN-{n}\tomnimarket\tlab\t-\tfix {n}\\nticket-criteria: OMN-{n}\\n"
    "> AC1: c -- falsifier: pytest\\nproves: AC1\tsonnet\n"
    for n in (9001, 9002, 9003)
)


def _run(lab: _Lab, **extra: Any) -> int:
    return runtime_fill_tick.main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
        ],
        store=lab.store,
        environ=lab.environ,
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
        deliver_alarm=lab._deliver,
        **extra,
    )


def test_a_backfill_over_its_memory_limit_leaves_every_line_placed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [], queued=QUEUED)
    over = (sys.executable, "-c", "held = bytearray(4 * 1024**3)")
    assert _run(lab, floor_command=over) == 0
    assert sorted(lab.sent) == ["q-9001", "q-9002", "q-9003"]
    out = capsys.readouterr().out
    assert out.startswith("FILL running=0 ")
    assert "placed=3" in out
    assert "UNREAD backfill: the step's process ended rc=1" in out
    # The pass still counts toward the floor alarm.
    assert lab.kept()["floor"]["passes_under"] == 1


def test_each_stage_is_written_before_a_pass_that_dies_in_the_backfill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [], queued=QUEUED)

    def dies(*_: Any, **__: Any) -> Any:
        def keep(_reading: ModelFloorBackfillRequest) -> ModelFloorBackfillResult:
            raise KeyboardInterrupt  # stands for a kill: nothing after it runs

        return keep

    monkeypatch.setattr(runtime_fill_tick, "floor_keeper", dies)
    with pytest.raises(KeyboardInterrupt):
        _run(lab)
    err = capsys.readouterr().err
    stages = [line.split()[1] for line in err.splitlines() if line.startswith("STAGE ")]
    assert stages == [
        "lanes-read",
        "placement-start",
        "line",
        "line",
        "line",
        "placement-done",
        "backfill-start",
        # The rows are flushed in a ``finally``, so this step is written as the pass dies (OMN-28006).
        "report",
    ]
    assert "placement-done leased=3 placed=3" in err


def test_a_backfill_out_of_time_is_ended_and_named(tmp_path: Path) -> None:
    refusals: list[str] = []

    def fallback(reading: ModelFloorBackfillRequest) -> ModelFloorBackfillResult:
        refusals.append(reading.refusal)
        return ModelFloorBackfillResult(count=0, floor=30, passes_under=1)

    keep = isolated_floor_keeper(
        (sys.executable, "-c", "import time; time.sleep(60)"),
        ModelFloorProcessSettings(memory_limit_mib=1024),
        tmp_path,
        {},
        lambda: datetime.now(UTC),
        datetime.now(UTC) + timedelta(seconds=2),
        fallback,
    )
    result = keep(ModelFloorBackfillRequest(count=0, floor=30, pending=0))
    assert result.unread == ("backfill: the step's process ran out of time",)
    assert refusals == ["backfill-failed"]


def _cgroup(root: Path, *, limit: str, used_mib: int, file_mib: int = 0) -> Path:
    root.mkdir()
    (root / "memory.max").write_text(f"{limit}\n")
    (root / "memory.current").write_text(f"{used_mib * MIB}\n")
    (root / "memory.stat").write_text(f"anon 1\ninactive_file {file_mib * MIB}\n")
    return root


def test_runners_that_fit_counts_the_memory_left_without_the_file_cache(
    tmp_path: Path,
) -> None:
    def fit(name: str, **kept: Any) -> int | None:
        return runners_that_fit(
            ModelPassMemorySettings(
                runner_mib=260,
                reserve_mib=768,
                cgroup_dir=str(_cgroup(tmp_path / name, **kept)),
            )
        )

    assert fit("pod", limit=str(4096 * MIB), used_mib=900, file_mib=600) == 11
    assert fit("full", limit=str(4096 * MIB), used_mib=4000) == 0
    assert fit("unbounded", limit="max", used_mib=900) is None


def test_a_pass_places_no_more_runners_than_its_memory_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [], queued=QUEUED)
    cgroup = _cgroup(tmp_path / "cgroup", limit=str(1600 * MIB), used_mib=300)
    monkeypatch.setattr(
        runtime_fill_tick,
        "pass_memory_settings",
        lambda: ModelPassMemorySettings(
            runner_mib=260, reserve_mib=768, cgroup_dir=str(cgroup)
        ),
    )
    assert _run(lab) == 0
    assert len(lab.sent) == 2
    captured = capsys.readouterr()
    assert "placed=2" in captured.out
    assert "placement-start room=2 fit=2" in captured.err


def test_the_child_process_runs_the_floor_step_and_writes_its_result(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    reading, result = tmp_path / "reading.json", tmp_path / "result.json"
    reading.write_text(
        ModelFloorBackfillRequest(count=0, floor=30, pending=0).model_dump_json()
    )
    code = runtime_fill_tick.main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--floor-reading",
            str(reading),
            "--floor-result",
            str(result),
            "--floor-ends",
            str(int((T0 + timedelta(seconds=500)).timestamp())),
        ],
        store=lab.store,
        environ=lab.environ,
        now=lambda: T0,
        deliver_alarm=lab._deliver,
    )
    assert code == 0
    kept = ModelFloorBackfillResult.model_validate_json(result.read_text())
    assert len(kept.stored) == 1
    assert list(lab.lanes()) == list(kept.stored)
