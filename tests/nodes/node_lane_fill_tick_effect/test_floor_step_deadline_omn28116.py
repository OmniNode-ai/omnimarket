# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC8 (OMN-28003): the floor step has only the time the job has left; it stops inside it and stores what it derived.

Every test runs ``main``, the CronJob's own entry, with the fakes of ``test_floor_backfill``. Time passes only where the
derivation spends it, one second for each ticket looked up or each clone read, on a clock that ``main`` reads.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect import runtime_floor_backfill
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.floor_site import SiteIndex
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
    ModelSiteRepo,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process import (
    ModelFloorProcessSettings,
    isolated_floor_keeper,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import T0, _issue, _Lab

pytestmark = pytest.mark.unit

#: When the floor step ends, from the contract's ``pass_budget``: the deadline less the margin and the closing
#: (590 - 30 - 60).
JOB_S = 500


class _TimedLab(_Lab):
    """A lab whose clock moves when the derivation works."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        left_s: int,
        tickets: int = 200,
    ) -> None:
        super().__init__(tmp_path, [_issue(9000 + n) for n in range(1, tickets + 1)])
        self.elapsed = 0.0
        self.looked_up = 0
        self.left_s = left_s
        self.started = tmp_path / "started"
        self.started.write_text(f"{int(T0.timestamp()) - (JOB_S - left_s)}\n")
        # Each ticket's own derivation asks this once; the merge question is asked for all of them before, in ~2 ms.
        real = SiteIndex.absent_at_base

        def timed(index: SiteIndex, declared: str) -> bool:
            self.elapsed += 1.0
            self.looked_up += 1
            return real(index, declared)

        monkeypatch.setattr(SiteIndex, "absent_at_base", timed)

    def clock(self) -> datetime:
        return T0 + timedelta(seconds=self.elapsed)

    def tick(self) -> int:
        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                "40",
                "--max-lanes",
                "40",
                "--started-at-file",
                str(self.started),
            ],
            store=self.store,
            environ=self.environ,
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=self.clock,
            deliver_alarm=self._deliver,
        )


def test_the_derivation_stops_inside_the_time_left_and_stores_what_it_derived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path, monkeypatch, left_s=60)
    assert lab.tick() == 0
    assert lab.elapsed < lab.left_s
    assert 0 < lab.looked_up < 200
    assert len(lab.lanes()) == min(40, lab.looked_up)
    out = capsys.readouterr().out
    assert out.startswith("FILL running=0 ")
    assert (
        f"BACKFILL-DEADLINE stopped with {200 - lab.looked_up} open tickets not read"
        in out
    )


def test_a_step_with_too_little_time_left_is_skipped_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path, monkeypatch, left_s=25)
    assert lab.tick() == 0
    assert lab.looked_up == 0
    assert lab.lanes() == []
    out = capsys.readouterr().out
    assert out.startswith("FILL running=0 ")
    assert "BACKFILL-DEADLINE skipped: 25s left" in out
    # The pass still counts toward the floor alarm.
    assert lab.kept()["floor"]["passes_under"] == 1


def test_clone_reads_that_use_the_time_derive_nothing_from_part_of_the_clones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path, monkeypatch, left_s=60)
    lab.environ = {"OMNI_HOME": str(tmp_path)}
    read: list[str] = []
    clones = [tmp_path / f"repo{n}" for n in range(100)]

    def slow(clone: Path, *_: Any) -> ModelSiteRepo:
        lab.elapsed += 1.0
        read.append(clone.name)
        return ModelSiteRepo(repo=clone.name, base="dev", tree=frozenset())

    monkeypatch.setattr(runtime_floor_backfill, "_clones", lambda *_: clones)
    monkeypatch.setattr(runtime_floor_backfill, "_read_repo", slow)
    assert lab.tick() == 0
    assert lab.elapsed < lab.left_s
    assert 0 < len(read) < 100
    assert lab.looked_up == 0
    assert lab.lanes() == []
    out = capsys.readouterr().out
    assert (
        f"BACKFILL-DEADLINE skipped: the clone reads ran out of time at {len(read)} of 100"
        in out
    )


def test_a_step_with_time_to_spare_reads_every_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path, monkeypatch, left_s=JOB_S)
    assert lab.tick() == 0
    assert lab.looked_up == 200
    assert len(lab.lanes()) == 40
    assert "BACKFILL-DEADLINE" not in capsys.readouterr().out


def test_a_step_killed_for_time_names_the_part_it_was_in_and_the_parts_not_reached(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    child = (
        "import sys, time\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_process import FloorStepClock\n"
        "out = Path(sys.argv[sys.argv.index('--floor-result') + 1])\n"
        "step = FloorStepClock(out.with_name('floor-step'), lambda: datetime.now(UTC))\n"
        "step('queued-tickets')\n"
        "step('clone-reads')\n"
        "time.sleep(120)\n"
    )
    keep = isolated_floor_keeper(
        (sys.executable, "-c", child),
        ModelFloorProcessSettings(memory_limit_mib=1024),
        tmp_path,
        dict(os.environ),
        lambda: datetime.now(UTC),
        datetime.now(UTC) + timedelta(seconds=30),
        lambda _: ModelFloorBackfillResult(count=0, floor=30, passes_under=1),
    )
    result = keep(ModelFloorBackfillRequest(count=0, floor=30, pending=0))
    assert result.unread == (
        "backfill: the step's process ran out of time in clone-reads; "
        "not finished: clone-reads, job-history, derive, store, alarm",
    )
    assert "STAGE backfill-step name=queued-tickets seconds=" in capfd.readouterr().err
