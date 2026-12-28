# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fill pass reads the umbrella ticket set from the settings store once and judges every line on it (OMN-28116).

The store double answers the first read of the set and refuses every later one.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    LOADABLE,
    _reader,
    _run,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _limits,
    _line,
    _Pass,
)

pytestmark = pytest.mark.unit

_NODE = "node_umbrella_ticket_compute"


class _AnswersThenRefuses:
    """The settings store for the umbrella set alone: it answers ``answers`` reads and then does not answer."""

    def __init__(self, answers: int) -> None:
        self.answers = answers
        self.reads = 0

    async def read_current(self, overlay_id: str) -> Mapping[str, Any]:
        self.reads += 1
        if self.reads > self.answers:
            raise ConnectionError("the database refused the connection")
        return {
            "overlay_id": overlay_id,
            "loaded_at": datetime(2026, 12, 25, tzinfo=UTC).isoformat(),
            "document": {"umbrella_tickets": ["OMN-17427"]},
        }


def _declare(monkeypatch: pytest.MonkeyPatch, answers: int) -> _AnswersThenRefuses:
    store = _AnswersThenRefuses(answers)
    real = node_overlay_reader._declared_store

    def declared(overlay_id: str, environ: Mapping[str, str], **kwargs: Any) -> Any:
        if overlay_id == _NODE:
            return store
        return real(overlay_id, environ, **kwargs)

    monkeypatch.delenv("ONEX_UMBRELLA_TICKETS", raising=False)
    monkeypatch.setattr(node_overlay_reader, "_declared_store", declared)
    return store


def test_a_pass_whose_later_reads_are_refused_still_places_every_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in (1, 2)))
    store = _declare(monkeypatch, answers=1)
    assert lab.run(_limits({"max_parallel": 1})) == 0
    assert lab.kept()["refusal"] is None
    assert sorted(lab.sent) == ["q-1", "q-2"]
    assert store.reads == 1


def test_a_pass_whose_one_read_is_refused_leases_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Pass(tmp_path, _line("q-1", 1))
    store = _declare(monkeypatch, answers=0)
    lab.run(_limits({"max_parallel": 1}))
    refusal = lab.kept()["refusal"]
    assert refusal["kind"] == "store-unavailable"
    assert "NodeOverlayStoreUnansweredError" in refusal["detail"]
    assert lab.sent == []
    assert lab.queue.row("q-1") is None or lab.queue.row("q-1")["state"] == "queued"
    assert store.reads == 1


def test_the_plan_step_reads_once_and_hands_the_set_to_the_launch_step(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    root = ["--registry-root", str(tmp_path)]
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(LOADABLE, encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=4,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    state = InMemoryFloorStateStore()
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    assert _run(["queue-load", "--file", str(queue_file), *root], state, {}) == 0
    assert _run(["queue-settings", "--file", str(settings), *root], state, {}) == 0
    capsys.readouterr()
    store = _declare(monkeypatch, answers=1)
    environ = {
        cfg["command_env"]: _reader(tmp_path, [], truncated=False),
        fill.ENV_STEP_KEY: "run-1/plan",
    }
    assert _run(["queue-plan", *root], state, environ) == 0
    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)
    assert plan.take == ("q-a", "q-c", "q-d")
    assert plan.umbrella_tickets == ("OMN-17427",)
    assert store.reads == 1
