# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared producer starts the overlay consumer join check (OMN-23150 AC4).

The contract names the file that calls the node, the trigger reader accepts it, and a runtime tick
given to the node that runs that file reaches the join check and writes its reading row.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.node_start_reading import (
    installer_units,
    read_node_start,
    subscribes_to_tick,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.nodes.node_overlay_drift_compute.tests.join_support import (
    NODE,
    World,
    overlay,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

pytestmark = pytest.mark.unit

REPO = NODE.parents[3]
PRODUCER = "node_overlay_drift_compute_scheduled_effect"
TICK_AT = datetime(2026, 11, 12, 23, 0, tzinfo=UTC)


def _contract(node_dir: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        (node_dir / "contract.yaml").read_text(encoding="utf-8")
    )
    return loaded


def _read(path: str) -> str | None:
    target = REPO / path
    return target.read_text(encoding="utf-8") if target.is_file() else None


def test_contract_declares_a_caller_that_the_trigger_reader_accepts() -> None:
    start = read_node_start(NODE.name, _contract(NODE), installer_units(_read), _read)

    assert start.problems == ()
    assert "callers" in start.holds


def test_a_runtime_tick_to_the_declared_producer_runs_the_join_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    producer = _contract(NODE.parent / PRODUCER)
    assert subscribes_to_tick(producer["event_bus"]["subscribe_topics"])
    caller = _contract(NODE)["runtime_dispatch"]["callers"][0]["path"]
    caller_module = importlib.import_module(
        caller.removeprefix("src/").removesuffix(".py").replace("/", ".")
    )
    monkeypatch.setattr(caller_module, "load_overlay", lambda _environ: overlay())

    declaration = producer["runtime"]["schedule_overlay"]["model"]
    module_name, _, class_name = declaration.rpartition(".")
    schedule = getattr(importlib.import_module(module_name), class_name)(
        job_id="join", run_interval_seconds=300, grace_seconds=60
    )
    ledger = InMemoryLedger()
    world = World()

    def build(declared: Any, environ: Any, write: bool) -> tuple[Any, str]:
        return world.handler(ledger if write else None, declared), "example-host"

    declared = producer["handler"]
    handler_class = getattr(
        importlib.import_module(declared["module"]), declared["class"]
    )
    event = handler_class(
        gate=ScheduleGate(PRODUCER, declaration=schedule),
        environ={},
        build=build,
        clock=lambda: TICK_AT,
    ).handle(
        ModelRuntimeTick(
            now=TICK_AT,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=TICK_AT,
            correlation_id=uuid4(),
            scheduler_id="fixture",
            tick_interval_ms=1000,
        )
    )

    assert event is not None
    assert event.outcome == "completed", event.detail
    assert "verdict=WORKING" in event.detail
    assert len(ledger.append_requests) == 1
