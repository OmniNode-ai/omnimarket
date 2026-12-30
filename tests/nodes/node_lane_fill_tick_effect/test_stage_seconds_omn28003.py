# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC16 (OMN-28003): a pass says how long each part took, a killed pass is told by the next one, a held line names
its holder.

Every test runs ``main``, the CronJob's own entry, with the fakes of ``test_floor_backfill`` and a clock the fakes move,
so each part's seconds are exact. A ``KeyboardInterrupt`` stands for the job's deadline: nothing after it runs.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lane_settlement import ModelLaneSettlement, ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import T0, _Lab

pytestmark = pytest.mark.unit


def _line(lane: str, ticket: str, *, p0: bool = False, pr: str = "-") -> str:
    mark = "priority: P0\\n" if p0 else ""
    return (
        f"{lane}\t{ticket}\tomnimarket\tlab\t{pr}\t{mark}fix it\\nticket-criteria: {ticket}\\n"
        "> AC1: c -- falsifier: pytest\\nproves: AC1\tsonnet\n"
    )


class _TimedLab(_Lab):
    """Each fake moves the clock by what its part takes, and the part named in ``cut`` is killed."""

    def __init__(self, tmp_path: Path, **kwargs: Any) -> None:
        super().__init__(tmp_path, [], **kwargs)
        self.now = T0
        self.cut = ""
        self.unreadable = False
        #: Running lanes and the ticket and pull request their CLAIM names.
        self.holders: dict[str, tuple[str, str]] = {}

    def _take(self, part: str, seconds: int) -> None:
        if self.cut == part:
            raise KeyboardInterrupt
        self.now += timedelta(seconds=seconds)

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        self._take("lane-rows", 200)
        if self.unreadable:
            raise LaneQueueInputError("lane-rows: not read")
        names = frozenset(self.holders)
        return ModelLaneRows(
            claimed=names,
            running=names,
            open_claims=tuple(
                ModelOpenClaim(
                    lane=lane,
                    at=T0 - timedelta(minutes=5),
                    host="h1",
                    run=f"rlane-{lane}-1",
                    ticket=ticket,
                    pr=pr,
                )
                for lane, (ticket, pr) in self.holders.items()
            ),
            # A running lane that names a pull request is a second lane of it here.
            pr_holders={
                pr: ModelPrHolder(seconds=(lane,))
                for lane, (_, pr) in self.holders.items()
                if pr
            },
        )

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        self._take("host-settle", 40)
        return super()._settle_lanes(lanes)

    def _make_placer(self, settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
        self._take("placer", 5)
        place = super()._make_placer(settings)

        def timed(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str] | None:
            self._take("placement", 30)
            return place(line)

        return timed

    def tick(self, *flags: str) -> int:
        return runtime_fill_tick.main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                "30",
                "--max-lanes",
                "40",
                *flags,
            ],
            store=self.store,
            environ=self.environ,
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: self.now,
            deliver_alarm=self._deliver,
        )

    def record(self) -> dict[str, Any]:
        text = self.queue.document(runtime_fill_tick.PREVIOUS_PASS_KEY)
        assert text is not None
        return dict(json.loads(text))


def _stages(err: str) -> dict[str, str]:
    return {
        line.split()[1]: line for line in err.splitlines() if line.startswith("STAGE ")
    }


def test_a_pass_prints_the_seconds_of_each_part_of_the_lanes_read_and_placement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path, queued=_line("q-1", "OMN-9001"))
    assert lab.tick() == 0
    stages = _stages(capsys.readouterr().err)
    for part, seconds in (
        ("settings-read", "0.0"),
        ("lane-rows-read", "200.0"),
        ("host-settle", "40.0"),
        ("placer-ready", "5.0"),
        ("plan-done", "0.0"),
        ("placement-done", "30.0"),
        ("backfill-done", "0.0"),
    ):
        assert f" seconds={seconds} " in stages[part], part
    assert "previous-pass-cut" not in stages


@pytest.mark.parametrize(
    ("cut", "reached", "kept"),
    [
        ("lane-rows", "settings-read", "settings-read=0.0"),
        ("host-settle", "lane-rows-read", "lane-rows-read=200.0"),
        ("placer", "host-settle", "lane-rows-read=200.0 host-settle=40.0"),
        ("placement", "plan-done", "host-settle=40.0 placer-ready=5.0 plan-done=0.0"),
    ],
)
def test_the_pass_after_a_killed_one_prints_the_stage_it_reached(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cut: str,
    reached: str,
    kept: str,
) -> None:
    lab = _TimedLab(tmp_path, queued=_line("q-1", "OMN-9001"))
    lab.cut = cut
    with pytest.raises(KeyboardInterrupt):
        lab.tick()
    capsys.readouterr()
    lab.cut = ""
    lab.now = T0 + timedelta(minutes=10)
    assert lab.tick() == 0
    told = _stages(capsys.readouterr().err)["previous-pass-cut"]
    assert f"started=2026-12-22T02:00:00Z reached={reached} " in told
    assert kept in told
    # A pass that ended is not told again.
    assert lab.tick() == 0
    assert "previous-pass-cut" not in _stages(capsys.readouterr().err)


def test_a_killed_pass_leaves_what_the_last_placing_pass_counted_from(
    tmp_path: Path,
) -> None:
    lab = _TimedLab(tmp_path)
    assert lab.tick() == 0
    before = lab.record()
    lab.now = T0 + timedelta(minutes=10)
    lab.cut = "host-settle"
    with pytest.raises(KeyboardInterrupt):
        lab.tick()
    after = lab.record()
    assert (after["read_at"], after["settled"]) == (
        before["read_at"],
        before["settled"],
    )
    assert after["reached"]["stage"] == "lane-rows-read"
    assert after["reached"]["ended"] is False


def test_a_pass_that_refused_is_not_told_as_killed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path)
    lab.unreadable = True
    assert lab.tick() != 0
    lab.unreadable = False
    capsys.readouterr()
    assert lab.tick() == 0
    assert "previous-pass-cut" not in _stages(capsys.readouterr().err)


def test_a_dry_run_keeps_no_stage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _TimedLab(tmp_path)
    lab.cut = "host-settle"
    with pytest.raises(KeyboardInterrupt):
        lab.tick()
    lab.cut = ""
    kept = lab.record()
    capsys.readouterr()
    assert lab.tick("--dry-run") == 0
    assert "previous-pass-cut" in _stages(capsys.readouterr().err)
    assert lab.record() == kept


@pytest.mark.parametrize(
    ("holder", "line", "reason"),
    [
        (
            ("OMN-9001", ""),
            _line("q-held", "OMN-9001", p0=True),
            "not taken: another lane or line holds its ticket: held by q-holder",
        ),
        (
            ("OMN-9002", "omnimarket#7"),
            _line("q-held", "OMN-9001", p0=True, pr="omnimarket#7").replace(
                "fix it", "second-lane-pr=omnimarket#7\\nfix it"
            ),
            "not taken: a live lane or line holds its pull request: held by q-holder",
        ),
    ],
)
def test_a_line_held_by_a_running_lane_names_it(
    tmp_path: Path, holder: tuple[str, str], line: str, reason: str
) -> None:
    lab = _TimedLab(tmp_path, queued=line)
    lab.holders = {"q-holder": holder}
    assert lab.tick() == 0
    assert lab.sent == []
    assert lab.kept()["p0_unplaced"] == [f"q-held: {reason}"]
    row = lab.queue.row("q-held")
    assert row is not None
    assert row["reason"] == reason


def test_a_line_held_by_a_line_of_the_same_pass_names_it(tmp_path: Path) -> None:
    lab = _TimedLab(
        tmp_path,
        queued=_line("q-first", "OMN-9001", p0=True)
        + _line("q-second", "OMN-9001", p0=True),
    )
    assert lab.tick() == 0
    assert lab.sent == ["q-first"]
    assert lab.kept()["p0_unplaced"] == [
        "q-second: not taken: another lane or line holds its ticket: held by q-first"
    ]
