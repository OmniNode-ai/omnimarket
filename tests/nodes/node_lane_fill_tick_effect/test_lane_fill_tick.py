# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill-tick pass (OMN-28003): the floor and ceiling rule, one queued lane sent end to end, every refusal typed.

Every test runs ``main``, the CronJob's own entry, with the queue's store, the ledger read and the runner replaced by
fakes, so the contract's real ``lane_queue`` block, the plan and launch steps and the exit codes are the ones that run.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier, BrokenBarrierError
from typing import Any

import pytest

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.lane_settlement import (
    ModelLaneSettlement,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    LaneQueueInputError,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    EnumLaneFillRefusal,
    ModelLaneFillTickRequest,
    ModelLaneFillTickResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import (
    LAST_RUN_FILE,
    main,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)
FIT = "\\nticket-criteria: OMN-{n}\\n> AC1: c -- falsifier: f\\nproves: AC1"
QUEUE = "".join(
    f"q-{n}\tOMN-{n}\tomnimarket\tlab\t-\tfix {n}{FIT.format(n=n)}\tsonnet\n"
    for n in (1, 2, 3)
)


def _settings(ceiling: int = 40) -> lane_queue.ModelLaneQueueSettings:
    return lane_queue.ModelLaneQueueSettings(
        max_running_lanes=ceiling,
        runner="/opt/runner.py",
        place_flags=("--flag",),
        secret_folder="/folder",
        secret_names=(),
    )


class _Lab:
    """One pass's world: the queue's store, the lanes running, and what the fake runner was asked to place."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        settings: lane_queue.ModelLaneQueueSettings | None = None,
        running: int = 0,
        unreadable: bool = False,
        no_runner: bool = False,
    ) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir(exist_ok=True)
        self.plans = tmp_path / "plans"
        self.plans.mkdir(exist_ok=True)
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: T0, lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))
        if settings is not None:
            self.queue.put_document(SETTINGS_KEY, settings.model_dump_json())
        self.sent: list[str] = []
        self.refuse: set[str] = set()
        self._running = running
        self._unreadable = unreadable
        self._no_runner = no_runner

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        if self._unreadable:
            raise LaneQueueInputError(
                "lane-rows: ONEX_LEDGER_BUS_READ_COMMAND is not set"
            )
        names = frozenset(f"r{i}" for i in range(self._running))
        return ModelLaneRows(claimed=names, running=names)

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        """Every lane the rows name is alive on its host."""
        return ModelLaneSettlement(live=len(lanes.running), running=lanes.running)

    def _make_placer(self, settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
        if self._no_runner:
            raise LaneQueueInputError("runner: /opt/runner.py is not on this host")

        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.sent.append(line.lane)
            if line.lane in self.refuse:
                return 2, f"REFUSED SITE-UNDECLARED the line for {line.lane}"
            return 0, f"PLACED lane={line.lane}"

        return place

    def run(self, floor: int = 30, ceiling: int = 30) -> int:
        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                str(floor),
                "--max-lanes",
                str(ceiling),
            ],
            store=self.store,
            environ={},
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: T0,
        )

    def kept(self) -> dict[str, object]:
        return dict(json.loads((self.state / LAST_RUN_FILE).read_text())["result"])


def _one_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Which leased line takes a free slot depends on thread timing; one worker places them in queue order."""

    def one_worker(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        return ModelLaneQueueLimits(max_parallel=1)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", one_worker)


def test_one_queued_lane_is_sent_end_to_end_and_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _one_at_a_time(monkeypatch)
    lab = _Lab(tmp_path, settings=_settings(), running=29)
    assert lab.run() == 0
    assert lab.sent == ["q-1"]
    assert (lab.queue.row("q-1") or {}).get("state") == "done"
    # The pass leased the other waiting lines in case the first was refused; each goes back with no attempt spent.
    spare = lab.queue.row("q-2") or {}
    assert (spare["state"], spare["attempts"]) == ("released", 0)
    assert capsys.readouterr().out.startswith(
        "FILL running=29 floor=30 ceiling=30 room=1 leased=3 placed=1 pending=3"
    )
    kept = lab.kept()
    assert (kept["running"], kept["room"], kept["placed"]) == (29, 1, 1)
    assert kept["placed_lanes"] == ["q-1"]


def test_nothing_is_sent_at_or_over_the_floor(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, settings=_settings(), running=30)
    assert lab.run() == 0
    assert lab.sent == []
    assert lab.kept()["room"] == 0
    assert lab.kept()["queue_empty"] is False


def test_the_operators_ceiling_in_the_settings_caps_the_room(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, settings=_settings(ceiling=1), running=0)
    assert lab.run() == 0
    assert lab.sent == ["q-1"]
    assert lab.kept()["ceiling"] == 1


def test_an_empty_queue_under_the_floor_says_queue_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    assert lab.run() == 0
    assert sorted(lab.sent) == ["q-1", "q-2", "q-3"]
    capsys.readouterr()
    assert lab.run() == 0
    assert "QUEUE-EMPTY" in capsys.readouterr().out
    assert lab.kept()["queue_empty"] is True


def test_absent_settings_refuse_before_any_line_is_leased(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, running=0)
    assert lab.run() == 69
    assert "FILL REFUSED settings-absent" in capsys.readouterr().out
    assert lab.sent == []
    assert lab.queue.row("q-1") is None


def test_an_unreadable_ledger_refuses_with_the_room_unknown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), unreadable=True)
    assert lab.run() == 69
    out = capsys.readouterr().out
    assert out.startswith("FILL REFUSED lanes-unreadable")
    assert "ONEX_LEDGER_BUS_READ_COMMAND" in out
    assert lab.sent == []


def test_a_host_without_the_runner_refuses_and_leaves_every_line_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), no_runner=True)
    assert lab.run() == 69
    assert "FILL REFUSED runner-absent" in capsys.readouterr().out
    assert lab.kept()["refusal"] == {
        "kind": EnumLaneFillRefusal.RUNNER_ABSENT.value,
        "detail": "runner: /opt/runner.py is not on this host",
    }
    assert lab.queue.row("q-1") is None


def test_a_floor_above_the_ceiling_is_not_a_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ValueError, match="above the ceiling"):
        ModelLaneFillTickRequest(min_lanes=41, max_lanes=40, run_seconds=540)
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    assert lab.run(floor=50, ceiling=40) == 78
    assert "FILL REFUSED bad-bounds" in capsys.readouterr().out
    assert lab.kept()["refusal"] is not None
    assert lab.sent == []


def test_a_missing_directory_refuses_with_exit_78(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "--state-dir",
            str(tmp_path / "nope"),
            "--plans-today-dir",
            str(tmp_path),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
        ],
        store=InMemoryFloorStateStore(),
        environ={},
    )
    assert code == 78
    assert "FILL REFUSED directory-missing" in capsys.readouterr().out


def test_contract_declares_the_completed_terminal_event() -> None:
    import yaml

    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_lane_fill_tick_effect/contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text())
    assert (
        contract["terminal_event"] == "onex.evt.omnimarket.lane-fill-tick-completed.v1"
    )
    assert (
        contract["topics"]["lane_fill_tick_completed"]
        == "onex.evt.omnimarket.lane-fill-tick-completed.v1"
    )


def test_a_dry_run_reads_every_input_and_leases_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), running=29)
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "30",
            "--dry-run",
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 0
    assert lab.sent == []
    assert lab.queue.row("q-1") is None
    assert capsys.readouterr().out.startswith(
        "FILL DRY-RUN running=29 floor=30 ceiling=30 room=1 leased=0 placed=0 pending=0"
    )
    assert lab.kept()["dry_run"] is True


def test_a_dry_run_without_the_runner_still_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), no_runner=True)
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "30",
            "--dry-run",
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 69
    assert "FILL REFUSED runner-absent" in capsys.readouterr().out


def test_a_pod_placement_keeps_its_scratch_on_the_named_volume_and_drops_the_systemd_scope(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import (
        pod_placement_config,
    )

    config = {
        "launch_prefix": ["systemd-run", "--scope"],
        "task_dir": str(tmp_path / "state/lane-queue"),
        "place_environment": {
            "TMPDIR": str(tmp_path / "state/lane-queue/tmp"),
            "K": "v",
        },
    }
    scratch = tmp_path / "registry/.onex_state/placement-tmp"

    placed = pod_placement_config(config, scratch)

    assert placed["launch_prefix"] == []
    assert placed["place_environment"] == {"TMPDIR": str(scratch), "K": "v"}
    assert placed["task_dir"] == config["task_dir"]
    assert scratch.is_dir()
    # With no scratch directory named the queue's own environment stands.
    assert (
        pod_placement_config(config)["place_environment"] == config["place_environment"]
    )


# OMN-28116: the CronJob counts its deadline from the job's start, and the prepare step and the plan spend most of it.


def _budgeted(lab: _Lab, started_ago_s: int, tmp_path: Path) -> int:
    stamp = tmp_path / "pass-started"
    stamp.write_text(f"{int(T0.timestamp()) - started_ago_s}\n", encoding="utf-8")
    return main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--started-at-file",
            str(stamp),
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )


def test_the_contract_declares_the_pass_budget() -> None:
    budget = load_packaged_contract_section("node_lane_fill_tick_effect", "pass_budget")
    assert isinstance(budget, dict)
    assert set(budget) == {
        "deadline_s",
        "placement_s",
        "margin_s",
        "closing_s",
        "lease_factor",
    }
    assert budget["placement_s"] + budget["margin_s"] < budget["deadline_s"]


def test_a_pass_past_its_last_start_time_leases_nothing_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    budget = load_packaged_contract_section("node_lane_fill_tick_effect", "pass_budget")
    assert isinstance(budget, dict)
    last_start = budget["deadline_s"] - budget["placement_s"] - budget["margin_s"]
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    assert _budgeted(lab, last_start + 1, tmp_path) == 0
    assert lab.sent == []
    assert lab.queue.row("q-1") is None
    assert (lab.kept()["leased"], lab.kept()["room"]) == (0, 0)
    assert "no placement can start" in capsys.readouterr().out


def test_a_pass_places_no_more_than_the_waves_it_can_still_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def two_at_once(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        return ModelLaneQueueLimits(max_parallel=2)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", two_at_once)
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    assert _budgeted(lab, 250, tmp_path) == 0
    assert len(lab.sent) == 2
    (waiting,) = {"q-1", "q-2", "q-3"} - set(lab.sent)
    left = lab.queue.row(waiting) or {}
    assert (left["state"], left.get("attempts", 0)) == ("released", 0)
    assert (lab.kept()["leased"], lab.kept()["placed"]) == (3, 2)


def test_a_refused_line_gives_its_slot_to_the_next_one_in_the_same_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-22T03:20Z: 12 lines leased for a room of 13, 7 placed, and the 5 refused slots stayed empty for ten minutes."""
    _one_at_a_time(monkeypatch)
    lab = _Lab(tmp_path, settings=_settings(), running=29)
    lab.refuse = {"q-1"}
    assert lab.run() == 0
    # One lane of room: the first line is refused, the second takes its slot, and nothing goes past the room.
    assert lab.sent == ["q-1", "q-2"]
    assert (lab.kept()["room"], lab.kept()["placed"]) == (1, 1)
    spare = lab.queue.row("q-3") or {}
    assert (spare["state"], spare["attempts"]) == ("released", 0)


def test_a_refused_line_frees_its_place_until_the_room_is_full_or_the_queue_is_empty(
    tmp_path: Path,
) -> None:
    """More refusals than a fixed multiple of the room still leave no place empty while a line waits."""
    lab = _Lab(tmp_path, settings=_settings(), running=29)
    more = QUEUE
    for n in (1, 2, 3):
        more = more.replace(f"q-{n}", f"q-{n + 3}").replace(f"OMN-{n}", f"OMN-{n + 3}")
    lab.queue.enqueue_documents(lane_queue.read_lines(more))
    lab.refuse = {f"q-{n}" for n in range(1, 6)}
    assert lab.run() == 0
    assert "q-6" in lab.sent
    assert (lab.kept()["room"], lab.kept()["placed"]) == (1, 1)


def test_a_pass_that_leases_past_its_room_never_places_past_the_ceiling(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, settings=_settings(ceiling=30), running=28)
    assert lab.run() == 0
    assert (lab.kept()["leased"], lab.kept()["placed"], len(lab.sent)) == (3, 2, 2)


@pytest.mark.parametrize(
    ("ceiling", "side_by_side"),
    [(40, 3), (31, 2)],
    ids=["ceiling-above-the-floor", "ceiling-binds"],
)
def test_lines_are_tried_side_by_side_up_to_the_ceilings_room(
    tmp_path: Path, ceiling: int, side_by_side: int
) -> None:
    """2026-12-24T04:00Z: a room of 4 put 4 placements in flight, refused lines held them, and 9 of 97 leased lines were tried."""
    together = Barrier(side_by_side)
    met: list[str] = []

    class _Together(_Lab):
        def _make_placer(
            self, settings: lane_queue.ModelLaneQueueSettings, /
        ) -> Placer:
            def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
                self.sent.append(line.lane)
                # Returns only when this many placements are in flight at once; a narrower pass breaks the barrier.
                try:
                    together.wait(timeout=2)
                    met.append(line.lane)
                except BrokenBarrierError:
                    pass
                return 2, f"REFUSED SITE-UNDECLARED the line for {line.lane}"

            return place

    # One lane under the floor of 30.
    lab = _Together(tmp_path, settings=_settings(ceiling=ceiling), running=29)
    assert lab.run(ceiling=ceiling) == 0
    assert len(met) >= side_by_side


def test_an_unreadable_start_stamp_refuses_before_any_line_is_leased(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--started-at-file",
            str(tmp_path / "absent"),
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 78
    assert "FILL REFUSED bad-bounds" in capsys.readouterr().out
    assert lab.queue.row("q-1") is None


def test_the_pass_writes_when_the_pods_wait_on_its_runners_must_end(
    tmp_path: Path,
) -> None:
    """A runner follows its lane until the lane ends, so an unbounded wait held every pod past the job's deadline."""
    budget = load_packaged_contract_section("node_lane_fill_tick_effect", "pass_budget")
    assert isinstance(budget, dict)
    lab = _Lab(tmp_path, settings=_settings(), running=0)
    stamp = tmp_path / "pass-started"
    started = int(T0.timestamp()) - 100
    stamp.write_text(f"{started}\n", encoding="utf-8")
    until = tmp_path / "wait-until"
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--started-at-file",
            str(stamp),
            "--wait-until-file",
            str(until),
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 0
    assert int(until.read_text()) == started + budget["deadline_s"] - budget["margin_s"]


@pytest.mark.parametrize(
    ("given", "floor", "code"),
    [({"settings": None}, 30, 69), ({"settings": _settings()}, 50, 78)],
    ids=["settings-absent", "bad-bounds"],
)
def test_a_refusal_before_a_ceiling_is_read_reports_no_ceiling(
    tmp_path: Path,
    given: dict[str, Any],
    floor: int,
    code: int,
) -> None:
    lab = _Lab(tmp_path, running=0, **given)
    assert lab.run(floor=floor) == code
    assert lab.kept()["ceiling"] is None


def test_a_refusal_after_the_ceiling_is_read_reports_it(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, settings=_settings(ceiling=12), no_runner=True)
    assert lab.run() == 69
    assert lab.kept()["ceiling"] == 12


def test_a_result_without_a_ceiling_field_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match="ceiling"):
        ModelLaneFillTickResult.model_validate(
            {
                "min_lanes": 30,
                "running": 0,
                "room": 0,
                "leased": 0,
                "placed": 0,
                "pending": 0,
                "refusal": {"kind": "store-unavailable", "detail": "no answer"},
            }
        )


def test_a_pass_that_was_not_refused_needs_a_ceiling() -> None:
    with pytest.raises(ValueError, match="ceiling is absent"):
        ModelLaneFillTickResult(
            min_lanes=30,
            ceiling=None,
            running=0,
            room=0,
            leased=0,
            placed=0,
            pending=0,
        )
