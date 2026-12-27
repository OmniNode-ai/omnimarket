# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill pass warns while work is still left (OMN-28003 AC15).

QUEUE-EMPTY prints only once nothing is left to send. A pass whose stored lines cover less than the declared warning
time of placements (``queue_low_seconds`` of the ``lane_queue_limits`` record) prints QUEUE-LOW first. Every test runs
``main``, so the stored setting reaches the handler the way the CronJob carries it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _settings,
)

pytestmark = pytest.mark.unit


class _Claimed(_Lab):
    """A pass whose ledger read holds one remote CLAIM for each of ``ages`` (minutes before the pass)."""

    def __init__(
        self, tmp_path: Path, ages: tuple[int, ...], *, running: int, probes: int = 0
    ) -> None:
        super().__init__(tmp_path, settings=_settings(), running=running)
        names = [f"sent-{i}" for i in range(len(ages))]
        names += [f"install-probe-{i}" for i in range(probes)]
        self._claims = tuple(
            ModelOpenClaim(
                lane=name,
                at=T0 - timedelta(minutes=age),
                host="h",
                run=f"rlane-{name}",
                ticket="OMN-9",
            )
            for name, age in zip(names, ages + (5,) * probes, strict=True)
        )

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        return super()._read_lanes(since, until)._replace(remote_claims=self._claims)


def _limits(monkeypatch: pytest.MonkeyPatch, queue_low_seconds: int | None) -> None:
    def read(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        return ModelLaneQueueLimits(max_parallel=1, queue_low_seconds=queue_low_seconds)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", read)


def test_queue_low_prints_while_lines_are_still_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """At the floor, 3 lines wait and 5 lanes were placed in the last hour; two older ones do not count."""
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50, 70, 90), running=30)
    assert lab.run() == 0
    out = capsys.readouterr().out
    assert "QUEUE-LOW stored=3 placements=5 seconds=3600" in out
    assert "QUEUE-EMPTY" not in out
    assert lab.kept()["queue_low"] == {
        "stored": 3,
        "placements": 5,
        "seconds": 3600,
    }


def test_queue_low_is_silent_when_the_stored_lines_cover_the_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20), running=30)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out
    assert lab.kept()["queue_low"] is None


def test_queue_low_counts_this_passs_own_placements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One lane of room: this pass places a line, leaving 2 stored against 2 earlier placements and its own."""
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (10, 20), running=29)
    assert lab.run() == 0
    assert "QUEUE-LOW stored=2 placements=3 seconds=3600" in capsys.readouterr().out


def test_queue_low_leaves_out_the_lanes_that_are_no_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20), running=30, probes=4)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out


def test_queue_low_is_off_while_the_store_holds_no_warning_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, None)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50), running=30)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out
