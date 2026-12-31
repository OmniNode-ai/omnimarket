# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28851: the pass and its floor step open the lane queue's live store by one road.

``main`` opens the store itself only when its caller handed it none, so these runs hand it none and replace the
road to the live store.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator import (
    runtime_floor_fill_work_queue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    T0,
    _issue,
    _Lab,
)

pytestmark = pytest.mark.unit


def _argv(lab: _Lab, *more: str) -> list[str]:
    return [
        "--state-dir",
        str(lab.state),
        "--plans-today-dir",
        str(lab.plans),
        "--min-lanes",
        "30",
        "--max-lanes",
        "40",
        *more,
    ]


def _run_with_no_store(lab: _Lab) -> int:
    return runtime_fill_tick.main(
        _argv(lab),
        environ=lab.environ,
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
        deliver_alarm=lab._deliver,
    )


def _live_store_is(
    monkeypatch: pytest.MonkeyPatch, store: ProtocolFloorStateStore
) -> list[Mapping[str, str]]:
    opened: list[Mapping[str, str]] = []

    def live_store(declared: Mapping[str, str]) -> ProtocolFloorStateStore:
        opened.append(declared)
        return store

    monkeypatch.setattr(runtime_floor_fill_work_queue, "live_store", live_store)
    return opened


def test_a_live_store_that_cannot_be_opened_refuses_the_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(declared: Mapping[str, str]) -> ProtocolFloorStateStore:
        raise ValueError("store-dsn-unset:planted")

    monkeypatch.setattr(runtime_floor_fill_work_queue, "live_store", refuse)
    lab = _Lab(tmp_path, [_issue(9001)])
    code = _run_with_no_store(lab)
    assert code != 0
    out = capsys.readouterr().out
    assert "FILL REFUSED store-unavailable" in out
    assert "store-dsn-unset:planted" in out
    assert lab.sent == []


def test_a_pass_with_no_store_runs_the_floor_step_as_a_child_and_keeps_its_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    opened = _live_store_is(monkeypatch, lab.store)
    commands: list[Sequence[str]] = []

    def child_keeper(command: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        commands.append(command)
        return kwargs["fallback"]

    monkeypatch.setattr(runtime_fill_tick, "isolated_floor_keeper", child_keeper)
    code = _run_with_no_store(lab)
    assert code == 0
    assert [command[1:3] for command in commands] == [
        ("-m", "omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick")
    ]
    # The pass went on with the store it opened: it read its settings there and its floor step stored a line there.
    assert len(opened) == 1
    assert list(lab.lanes()) == ["q-sprint-omn-9001"]


def test_the_child_process_opens_the_live_store_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    opened = _live_store_is(monkeypatch, lab.store)
    reading, result = tmp_path / "reading.json", tmp_path / "result.json"
    reading.write_text(
        ModelFloorBackfillRequest(count=0, floor=30, pending=0).model_dump_json()
    )
    code = runtime_fill_tick.main(
        _argv(
            lab,
            "--floor-reading",
            str(reading),
            "--floor-result",
            str(result),
            "--floor-ends",
            str(int((T0 + timedelta(seconds=500)).timestamp())),
        ),
        environ=lab.environ,
        now=lambda: T0,
        deliver_alarm=lab._deliver,
    )
    assert code == 0
    assert len(opened) == 1
    kept = ModelFloorBackfillResult.model_validate_json(result.read_text())
    assert len(kept.stored) == 1
    assert list(lab.lanes()) == list(kept.stored)
