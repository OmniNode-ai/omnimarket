# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass's cost is read from its log: one timed STAGE line per leased queue line and per report step (OMN-28006)."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _one_at_a_time,
    _settings,
)

pytestmark = pytest.mark.unit


def _stages(err: str, kind: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith(f"STAGE {kind} ")]


def test_stage_timing_names_every_leased_line_and_every_report_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _one_at_a_time(monkeypatch)
    lab = _Lab(tmp_path, settings=_settings(), running=29)
    lab.refuse = {"q-1"}
    assert lab.run() == 0
    # What is placed does not change: q-1 is refused, q-2 takes its slot, q-3 goes back.
    assert lab.sent == ["q-1", "q-2"]
    assert (lab.kept()["leased"], lab.kept()["placed"]) == (3, 2 - 1)
    err = capsys.readouterr().err

    lines = _stages(err, "line")
    read = [
        re.match(r"STAGE line lane=(\S+) result=(\S+) took_s=\d+\.\d at=", line)
        for line in lines
    ]
    assert [m.groups() for m in read if m] == [
        ("q-1", "refuse"),
        ("q-2", "placed"),
        ("q-3", "release"),
    ]

    steps = _stages(err, "report")
    read = [
        re.match(r"STAGE report step=(\S+) result=(\S+) took_s=\d+\.\d at=", line)
        for line in steps
    ]
    assert [m.groups() for m in read if m] == [
        # No append command here, so the refused line's STATUS row is lost and the step says so.
        ("ledger-rows", "lost:1"),
        # The settings here name no --parent lane, so the closed line's report cannot be sent.
        ("waiting-report", "failed"),
        ("last-run", "ok"),
    ]
    assert err.index("STAGE backfill-done") < err.index("STAGE report ")


def test_stage_timing_reports_the_steps_of_a_refused_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), unreadable=True)
    assert lab.run() == 69
    err = capsys.readouterr().err
    assert _stages(err, "line") == []
    assert [line.split()[2] for line in _stages(err, "report")] == [
        "step=ledger-rows",
        "step=waiting-report",
        "step=last-run",
    ]


def test_stage_timing_measures_the_time_a_placement_takes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    at = [T0]

    class _Slow(_Lab):
        def _make_placer(
            self, settings: lane_queue.ModelLaneQueueSettings, /
        ) -> Placer:
            def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
                at[0] += timedelta(seconds=7)
                return 0, f"PLACED lane={line.lane}"

            return place

    lab = _Slow(tmp_path, settings=_settings(), running=29)
    main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "30",
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: at[0],
    )
    assert re.search(
        r"STAGE line lane=q-\d result=placed took_s=7\.0 ", capsys.readouterr().err
    )
