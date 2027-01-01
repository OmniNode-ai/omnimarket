# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC16 (OMN-28003): the holder a held line names, and which pass is told as killed, at their edges.

The holder is named when the run is also full, by the queue-plan verb as well as the fill pass, never as the line
itself, and no longer once it is gone. A pass killed before its first step ends is told; one that raised is not.
"""

from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lane_settlement import ModelLaneSettlement
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _ledger_row,
    _reader,
    _run,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import T0
from tests.nodes.node_lane_fill_tick_effect.test_stage_seconds_omn28003 import (
    _line,
    _stages,
    _TimedLab,
)

pytestmark = pytest.mark.unit

_TICKET_HELD = "not taken: another lane or line holds its ticket"
_PR_HELD = "not taken: a live lane or line holds its pull request"


def _pr_line(lane: str) -> str:
    return _line(lane, "OMN-9001", p0=True, pr="omnimarket#7").replace(
        "fix it", "second-lane-pr=omnimarket#7\\nfix it"
    )


_HELD = pytest.mark.parametrize(
    ("holder", "line", "reason"),
    [
        pytest.param(
            ("OMN-9001", ""),
            _line("q-held", "OMN-9001", p0=True),
            _TICKET_HELD,
            id="ticket",
        ),
        pytest.param(
            ("OMN-9002", "omnimarket#7"),
            _pr_line("q-held"),
            _PR_HELD,
            id="pull-request",
        ),
    ],
)

#: A floor and ceiling of one, which the one running lane of each case fills, so the pass has no room.
_NO_ROOM = ("--min-lanes", "1", "--max-lanes", "1")


@_HELD
def test_a_pass_with_no_room_still_names_the_holder_of_a_p0_line(
    tmp_path: Path, holder: tuple[str, str], line: str, reason: str
) -> None:
    lab = _TimedLab(tmp_path, queued=line)
    lab.holders = {"q-holder": holder}
    assert lab.tick(*_NO_ROOM) == 0
    assert lab.sent == []
    assert lab.kept()["p0_unplaced"] == [f"q-held: {reason}: held by q-holder"]


@_HELD
def test_a_holder_that_is_gone_is_cleared_from_a_line_the_full_run_leaves(
    tmp_path: Path, holder: tuple[str, str], line: str, reason: str
) -> None:
    lab = _TimedLab(tmp_path, queued=line)
    lab.holders = {"q-holder": holder}
    assert lab.tick(*_NO_ROOM) == 0
    row = lab.queue.row("q-held")
    assert row is not None
    assert row["reason"] == f"{reason}: held by q-holder"
    # The holder ended. Another lane, on other work, keeps the run full.
    lab.holders = {"q-other": ("OMN-9999", "")}
    assert lab.tick(*_NO_ROOM) == 0
    row = lab.queue.row("q-held")
    assert row is not None
    assert row["reason"] == ""
    assert lab.kept()["p0_unplaced"] == ["q-held: not taken: no room left (room 0)"]


def test_the_queue_plan_verb_names_the_running_lane_that_holds_a_line(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    store = InMemoryFloorStateStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines(_line("q-held", "OMN-9001")))
    queue.put_document(
        runtime_lane_queue_fill.SETTINGS_KEY,
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=6,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json(),
    )
    rows = [
        _ledger_row(
            "CLAIM",
            "q-holder",
            now - timedelta(minutes=30),
            "ticket=OMN-9001 | host=h1 | run=r1 | actor=script:onex-remote-lane",
        )
    ]
    config = runtime_lane_queue_fill.load_queue_config(str(tmp_path))
    environ = {
        config["lane_rows"]["command_env"]: _reader(tmp_path, rows, truncated=False),
        runtime_lane_queue_fill.ENV_STEP_KEY: "run-1/plan",
    }
    with contextlib.redirect_stdout(io.StringIO()) as output:
        assert (
            _run(["queue-plan", "--registry-root", str(tmp_path)], store, environ) == 0
        )
    assert json.loads(output.getvalue())["take"] == []
    row = queue.row("q-held")
    assert row is not None
    assert row["reason"] == f"{_TICKET_HELD}: held by q-holder"


@pytest.mark.parametrize(
    ("owners", "named"),
    [
        pytest.param({}, "", id="nobody"),
        pytest.param({"OMN-9001": ["q-self"]}, "", id="only-itself"),
        pytest.param({"OMN-9001": ["q-self", "q-other"]}, "q-other", id="and-another"),
    ],
)
def test_a_line_is_never_named_as_its_own_holder(
    owners: Mapping[str, list[str]], named: str
) -> None:
    assert HandlerQueuePlaces().holder(owners, "q-self", ("OMN-9001",)) == named


def test_a_pass_killed_before_its_first_step_ends_is_told(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab = _TimedLab(tmp_path)
    # A pass that ended comes first, so a kill that writes nothing leaves this ended record behind.
    assert lab.tick() == 0
    lab.now = T0 + timedelta(minutes=10)

    def killed(*_args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(runtime_fill_tick, "placement_settings", killed)
        with pytest.raises(KeyboardInterrupt):
            lab.tick()
    capsys.readouterr()
    lab.now = T0 + timedelta(minutes=20)
    assert lab.tick() == 0
    told = _stages(capsys.readouterr().err)["previous-pass-cut"]
    assert "started=2026-12-22T02:10:00Z reached=pass-start" in told


class _RaisingLab(_TimedLab):
    """The host settle raises while ``raising`` is set."""

    raising = True

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        if self.raising:
            raise RuntimeError("host settle failed")
        return super()._settle_lanes(lanes)


def test_a_pass_that_raised_is_not_told_as_killed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _RaisingLab(tmp_path)
    assert lab.tick() != 0
    assert lab.record()["reached"]["ended"] is True
    lab.raising = False
    capsys.readouterr()
    assert lab.tick() == 0
    assert "previous-pass-cut" not in _stages(capsys.readouterr().err)
