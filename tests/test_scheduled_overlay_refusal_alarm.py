# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scheduled node that cannot load its settings raises one alarm until they load again (OMN-26636)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.types import JsonType

from omnimarket.handlers.lab_alarm_scheduled_tick import ModelLabAlarmTickOutcome
from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_queue,
    exception_queue_state_dir,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionQueueRequest,
)
from omnimarket.nodes.node_lab_alarm_scheduled_effect.handlers.handler_lab_alarm_scheduled import (
    NODE_NAME,
    HandlerLabAlarmScheduled,
)
from omnimarket.nodes.node_lab_alarm_scheduled_effect.models import (
    ModelLabAlarmScheduleOverlay,
)
from tests.nodes.node_work_state_projection_scheduled_effect.support import T0, tick

pytestmark = pytest.mark.unit

OVERLAY_ID = "scheduled_alarm_probe_overlay"
NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"


class Store:
    """A settings store that raises, holds no record, or holds the schedule."""

    def __init__(self) -> None:
        self.down = False
        self.holds = False

    async def write_version(self, record: Mapping[str, JsonType]) -> bool:
        return False

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.down:
            raise ConnectionError("down")
        if not self.holds:
            return None
        return {
            "document": {
                "job_id": "probe",
                "run_interval_seconds": 300,
                "grace_seconds": 60,
                "alarm_overlay_id": "probe_alarm",
            }
        }


class Gate(ScheduleGate):
    """The real settings reader over the given store, read again on every tick."""

    def __init__(self, store: Store) -> None:
        super().__init__(NODE_NAME)
        self.store = store

    def declaration(self) -> ModelScheduleDeclaration:
        return load_structured_overlay(
            OVERLAY_ID,
            ModelLabAlarmScheduleOverlay,
            {},
            store=self.store,
            files=False,
        )


def alarm_tick(**_: object) -> ModelLabAlarmTickOutcome:
    return ModelLabAlarmTickOutcome(failed=False, detail="ran")


def scheduled(store: Store) -> HandlerLabAlarmScheduled:
    return HandlerLabAlarmScheduled(gate=Gate(store), tick=alarm_tick)


@pytest.fixture(autouse=True)
def _queue_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path))


def open_alarms() -> list[str]:
    queue = create_handler_exception_queue().handle(
        ModelExceptionQueueRequest(exception_queue_state_dir(), "orchestrator")
    )
    return [str(row["key"]) for row in queue.rows]


def key(cause: str) -> str:
    return f"node={NODE_NAME} overlay={OVERLAY_ID} cause={cause}"


@pytest.mark.parametrize(
    ("down", "cause"), [(True, "store-did-not-answer"), (False, "no-record")]
)
def test_each_cause_raises_one_alarm_however_often_the_tick_replays(
    down: bool, cause: str
) -> None:
    store = Store()
    store.down = down
    handler = scheduled(store)
    for _ in range(5):
        assert handler.handle(tick(T0)) is None
    assert open_alarms() == [key(cause)]
    # A restarted process finds the open row and adds none.
    assert scheduled(store).handle(tick(T0)) is None
    assert open_alarms() == [key(cause)]


def test_the_two_causes_alarm_separately_and_neither_repeats() -> None:
    store = Store()
    handler = scheduled(store)
    for down in (True, False, True, False):
        store.down = down
        handler.handle(tick(T0))
    assert sorted(open_alarms()) == [key("no-record"), key("store-did-not-answer")]


@pytest.mark.parametrize("restarted", [False, True])
def test_settings_that_load_again_close_the_alarm_and_a_new_failure_raises_one(
    restarted: bool,
) -> None:
    store = Store()
    handler = scheduled(store)
    handler.handle(tick(T0))
    assert open_alarms() == [key("no-record")]
    if restarted:
        handler = scheduled(store)
    store.holds = True
    assert handler.handle(tick(T0)) is not None
    assert open_alarms() == []
    store.holds = False
    handler.handle(tick(T0))
    assert open_alarms() == [key("no-record")]


def test_a_recovery_closes_only_its_own_nodes_alarm() -> None:
    scheduled(Store()).handle(tick(T0))
    ScheduledOverlayRefusalLatch("node_other").recovered()
    assert open_alarms() == [key("no-record")]


def _refusing_handlers() -> list[tuple[Path, ast.ExceptHandler]]:
    found = []
    for path in sorted(NODES.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ExceptHandler) and any(
                isinstance(call, ast.Attribute)
                and call.attr == "refuse"
                and isinstance(call.value, ast.Attribute)
                and call.value.attr in ("_refusals", "_latch")
                for call in ast.walk(node)
            ):
                found.append((path, node))
    return found


def test_every_scheduled_node_sends_both_causes_to_the_latch_and_reports_recovery() -> (
    None
):
    handlers = _refusing_handlers()
    assert len(handlers) > 30
    narrow = [
        path.name
        for path, handler in handlers
        if isinstance(handler.type, ast.Name)
        and handler.type.id == "NodeOverlayNotFoundError"
    ]
    assert narrow == []
    never_recovers = sorted(
        {
            path.name
            for path, _ in handlers
            if ".recovered()" not in path.read_text(encoding="utf-8")
        }
    )
    assert never_recovers == []
