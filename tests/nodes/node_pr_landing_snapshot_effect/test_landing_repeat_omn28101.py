# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing passes run in one long running process, one slot after another (OMN-28101).

Every limit comes from the settings store, a key that is not there is a named refusal, and a slot that never
ran is named rather than passed over. The faults here are planted: a pass that outlasts its slot, a gap
left by a restart and a program that ignores its limit.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import json
import signal
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml

import omnimarket.nodes.node_pr_landing_repeat_effect as node_package
import omnimarket.nodes.node_pr_landing_snapshot_effect as snapshot_package
from omnimarket.handlers.operating_limits import read_limits
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_operating_limits import ModelLandingRepeatLimits
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_pr_landing_repeat_effect.handlers import (
    handler_landing_repeat,
)
from omnimarket.nodes.node_pr_landing_repeat_effect.handlers.handler_landing_repeat import (
    HandlerLandingRepeat,
)
from omnimarket.nodes.node_pr_landing_repeat_effect.models.model_landing_repeat import (
    EnumLandingRepeatStatus,
    ModelLandingPassOutcome,
    ModelLandingRepeatRequest,
    ModelLandingRepeatResult,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

# 2026-11-20T00:00:00Z, a multiple of 300 s since the epoch.
BASE = 1795132800
LIMITS = {
    "slot_interval_seconds": 300,
    "slot_offset_seconds": 0,
    "watcher_facts_limit_seconds": 40,
    "snapshot_limit_seconds": 90,
    "stop_grace_seconds": 5,
}
DECLARATION = HandlerLandingRepeat().declaration()
NODE_DIR = Path(node_package.__file__).parent


class Call(NamedTuple):
    name: str
    limit_seconds: int
    grace_seconds: int


class Runner:
    """A clock and a pass runner: records each pass and lets a test make one take time or fail."""

    def __init__(
        self,
        start: float,
        effect: Callable[[int], tuple[float, int, bool]] | None = None,
    ) -> None:
        self.at: float = start
        self.effect = effect
        self.calls: list[tuple[float, Call]] = []

    def run_pass(self, call: Call) -> ModelLandingPassOutcome:
        number = len(self.calls)
        self.calls.append((self.at, call))
        took, code, over = self.effect(number) if self.effect else (1.0, 0, False)
        self.at += took
        return ModelLandingPassOutcome(name=call.name, exit_code=code, over_limit=over)


def _install(
    monkeypatch: pytest.MonkeyPatch,
    runner: Runner,
    document: dict[str, object] | None = LIMITS,
) -> list[str]:
    """Put the planted clock, runner and settings store under the handler."""
    store = InMemoryOverlayStore()
    if document is not None:
        asyncio.run(
            store.write_version(
                {"overlay_id": DECLARATION.limits_record, "document": document}
            )
        )
    lines: list[str] = []

    def wait(_self: HandlerLandingRepeat, seconds: float) -> None:
        runner.at += seconds

    monkeypatch.setattr(
        handler_landing_repeat,
        "read_limits",
        functools.partial(read_limits, store=store),
    )
    monkeypatch.setattr(
        HandlerLandingRepeat,
        "run_pass",
        lambda _self, name, _state, limit, grace: runner.run_pass(
            Call(name, limit, grace)
        ),
    )
    monkeypatch.setattr(
        HandlerLandingRepeat,
        "now",
        lambda _self: datetime.fromtimestamp(runner.at, UTC),
    )
    monkeypatch.setattr(HandlerLandingRepeat, "wait", wait)
    monkeypatch.setattr(
        HandlerLandingRepeat, "emit", lambda _self, line: lines.append(line)
    )
    return lines


def _run(
    tmp_path: Path,
    runner: Runner,
    *,
    slots: int,
    document: dict[str, object] | None = LIMITS,
) -> tuple[ModelLandingRepeatResult, list[dict[str, object]]]:
    with pytest.MonkeyPatch.context() as patch:
        lines = _install(patch, runner, document)
        result = HandlerLandingRepeat().handle(
            ModelLandingRepeatRequest(state_dir=str(tmp_path), max_slots=slots)
        )
    return result, [json.loads(line) for line in lines]


def _iso(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def test_both_passes_run_in_order_once_a_slot(tmp_path: Path) -> None:
    runner = Runner(BASE + 10)
    result, lines = _run(tmp_path, runner, slots=3)

    assert result.status is EnumLandingRepeatStatus.COMPLETED
    assert (result.completed, result.missed) == (3, 0)
    names = [call[1].name for call in runner.calls]
    assert names == ["watcher_facts", "snapshot_cutover"] * 3
    # The first slot runs at once; the later ones start on their boundaries.
    assert [call[0] for call in runner.calls[::2]] == [
        BASE + 10,
        BASE + 300,
        BASE + 600,
    ]
    assert [call[1].limit_seconds for call in runner.calls[:2]] == [40, 90]
    assert {call[1].grace_seconds for call in runner.calls} == {5}
    assert [line["missed_count"] for line in lines] == [0, 0, 0]


def test_the_declared_modules_are_programs_that_exist() -> None:
    for item in DECLARATION.passes:
        assert importlib.util.find_spec(f"{item.module}.__main__") is not None


@pytest.mark.parametrize("key", sorted(LIMITS))
def test_a_missing_limit_is_a_named_refusal_and_nothing_runs(
    tmp_path: Path, key: str
) -> None:
    runner = Runner(BASE)
    document = {name: value for name, value in LIMITS.items() if name != key}
    result, _ = _run(tmp_path, runner, slots=1, document=document)

    assert result.status is EnumLandingRepeatStatus.REFUSED
    assert "LIMITS_UNREAD" in result.detail
    assert f"keys={key}:" in result.detail
    assert runner.calls == []


def test_a_store_with_no_record_names_every_limit(tmp_path: Path) -> None:
    runner = Runner(BASE)
    result, _ = _run(tmp_path, runner, slots=1, document=None)

    assert result.status is EnumLandingRepeatStatus.REFUSED
    for key in ModelLandingRepeatLimits.model_fields:
        assert key in result.detail
    assert runner.calls == []


def test_planted_fault_a_pass_outlasting_two_slots_names_the_missed_one(
    tmp_path: Path,
) -> None:
    # The first slot's snapshot pass takes 700 s: the slot at +300 never runs, the one at +600 runs late.
    runner = Runner(BASE, lambda n: (700.0, 0, False) if n == 1 else (1.0, 0, False))
    result, lines = _run(tmp_path, runner, slots=3)

    assert (result.completed, result.missed) == (3, 1)
    assert lines[1]["missed_count"] == 1
    assert datetime.fromisoformat(str(lines[1]["first_missed"])) == _iso(BASE + 300)
    assert datetime.fromisoformat(str(lines[1]["last_missed"])) == _iso(BASE + 300)
    assert datetime.fromisoformat(str(lines[1]["slot"])) == _iso(BASE + 600)
    assert runner.calls[2][0] == BASE + 701


def test_a_slot_that_starts_late_but_inside_itself_is_not_missed(
    tmp_path: Path,
) -> None:
    runner = Runner(BASE, lambda n: (400.0, 0, False) if n == 1 else (1.0, 0, False))
    result, _ = _run(tmp_path, runner, slots=2)

    assert result.missed == 0
    assert runner.calls[2][0] == BASE + 401


def test_planted_fault_a_restart_gap_is_named_from_the_last_report(
    tmp_path: Path,
) -> None:
    _run(tmp_path, Runner(BASE), slots=1)
    result, lines = _run(tmp_path, Runner(BASE + 1210), slots=1)

    assert result.missed == 3
    assert datetime.fromisoformat(str(lines[0]["first_missed"])) == _iso(BASE + 300)
    assert datetime.fromisoformat(str(lines[0]["last_missed"])) == _iso(BASE + 900)


def test_a_restart_inside_a_slot_already_run_waits_for_the_next(
    tmp_path: Path,
) -> None:
    _run(tmp_path, Runner(BASE), slots=1)
    runner = Runner(BASE + 20)
    _run(tmp_path, runner, slots=1)

    assert runner.calls[0][0] == BASE + 300


def test_a_last_slot_ahead_of_the_clock_does_not_stall_the_loop(
    tmp_path: Path,
) -> None:
    _run(tmp_path, Runner(BASE + 86400), slots=1)
    runner = Runner(BASE)
    result, _ = _run(tmp_path, runner, slots=1)

    assert runner.calls[0][0] == BASE
    assert result.missed == 0


def test_the_offset_moves_every_boundary(tmp_path: Path) -> None:
    runner = Runner(BASE + 10)
    _run(
        tmp_path,
        runner,
        slots=2,
        document={**LIMITS, "slot_offset_seconds": 60},
    )

    assert runner.calls[2][0] == BASE + 60


def test_a_failed_or_overdue_pass_is_named_and_the_slots_go_on(tmp_path: Path) -> None:
    runner = Runner(BASE, lambda n: (40.0, -9, True) if n == 0 else (1.0, 0, False))
    result, lines = _run(tmp_path, runner, slots=2)

    assert result.completed == 2
    assert len(runner.calls) == 4
    first = lines[0]["passes"]
    assert first[0] == {"name": "watcher_facts", "exit_code": -9, "over_limit": True}
    assert first[1]["exit_code"] == 0


def test_the_heartbeat_reports_the_last_slot_and_a_failure_in_it(
    tmp_path: Path,
) -> None:
    _run(tmp_path, Runner(BASE, lambda _n: (1.0, 3, False)), slots=1)
    beat = json.loads(
        (tmp_path / DECLARATION.state_name / "last-run.json").read_text("utf-8")
    )

    assert beat["exit_code"] == 1
    assert datetime.fromisoformat(beat["result"]["slot"]) == _iso(BASE)


def _real(
    monkeypatch: pytest.MonkeyPatch, code: str, *, limit: int
) -> ModelLandingPassOutcome:
    monkeypatch.setattr(
        HandlerLandingRepeat,
        "argv",
        lambda _self, _name, _state: (sys.executable, "-c", code),
    )
    return HandlerLandingRepeat().run_pass("watcher_facts", "unused", limit, 1)


def test_a_real_program_over_its_limit_is_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _real(monkeypatch, "import time; time.sleep(60)", limit=1)

    assert outcome.over_limit is True
    assert outcome.exit_code == -signal.SIGTERM


def test_a_real_program_that_ignores_the_stop_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _real(
        monkeypatch,
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        limit=3,
    )

    assert outcome.over_limit is True
    assert outcome.exit_code == -signal.SIGKILL


def test_a_real_program_inside_its_limit_keeps_its_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _real(monkeypatch, "raise SystemExit(3)", limit=30)

    assert (outcome.exit_code, outcome.over_limit) == (3, False)


def test_a_pass_is_named_and_its_command_line_is_the_contracts(
    tmp_path: Path,
) -> None:
    argv = HandlerLandingRepeat().argv("watcher_facts", str(tmp_path))

    assert argv == (
        sys.executable,
        "-m",
        "omnimarket.nodes.node_pr_landing_watcher_facts_effect",
        "--state-dir",
        str(tmp_path / "landing-watcher-facts"),
    )


def test_a_pass_the_contract_does_not_declare_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        HandlerLandingRepeat().argv("sh", str(tmp_path))


def test_the_entry_point_refuses_with_exit_3_and_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = Runner(BASE)
    lines = _install(monkeypatch, runner, None)

    code = HandlerLandingRepeat.main(["--state-dir", str(tmp_path)])

    assert code == 3
    line = json.loads(lines[-1])
    assert line["status"] == "limits_refused"
    assert "slot_interval_seconds" in line["detail"]
    assert runner.calls == []


def test_a_termination_signal_is_a_normal_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = Runner(BASE)
    lines = _install(monkeypatch, runner)

    def stopped(_self: HandlerLandingRepeat, _seconds: float) -> None:
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(HandlerLandingRepeat, "wait", stopped)

    code = HandlerLandingRepeat.main(["--state-dir", str(tmp_path)])

    assert code == 0
    assert len(runner.calls) == 2
    assert "status" in json.loads(lines[-1])


def test_an_offset_outside_the_interval_is_refused(tmp_path: Path) -> None:
    runner = Runner(BASE)
    result, _ = _run(
        tmp_path,
        runner,
        slots=1,
        document={**LIMITS, "slot_offset_seconds": 300},
    )

    assert result.status is EnumLandingRepeatStatus.REFUSED
    assert runner.calls == []


def test_the_contract_routes_no_dispatch_to_the_loop() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    snapshot = (Path(snapshot_package.__file__).parent / "contract.yaml").read_text(
        encoding="utf-8"
    )

    assert contract["handler"]["class"] == HandlerLandingRepeat.__name__
    assert "handler_routing" not in contract
    assert "event_bus" not in contract
    assert HandlerLandingRepeat.__name__ not in snapshot


def test_the_node_package_exports_the_loop() -> None:
    assert node_package.HandlerLandingRepeat is HandlerLandingRepeat
    assert "HandlerLandingRepeat" in node_package.__all__


def _setting_request(document: dict[str, object]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": DECLARATION.limits_record,
            "key": "document",
            "value": document,
            "actor": ACTOR,
        }
    )


async def test_the_limits_record_is_settable_and_the_first_set_creates_it() -> None:
    handler, bus, _ = build({})

    await handler.handle(_setting_request(dict(LIMITS)))

    stored = [json.loads(value) for _topic, _key, value in bus.published]
    record = next(
        row for row in stored if row.get("overlay_id") == DECLARATION.limits_record
    )
    assert record["document"] == LIMITS


@pytest.mark.parametrize(
    "document",
    [
        {k: v for k, v in LIMITS.items() if k != "stop_grace_seconds"},
        {**LIMITS, "snapshot_limit_seconds": 0},
        {**LIMITS, "slot_offset_seconds": 300},
    ],
    ids=["a-key-missing", "a-zero-limit", "offset-outside-the-interval"],
)
async def test_a_record_the_loop_could_not_use_is_not_set(
    document: dict[str, object],
) -> None:
    handler, _bus, _ = build({})

    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_setting_request(document))


def test_the_entry_point_needs_a_state_directory() -> None:
    with pytest.raises(SystemExit) as refused:
        HandlerLandingRepeat.main([])
    assert refused.value.code == 2
