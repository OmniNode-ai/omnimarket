# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The join check's contract declares what starts it, and that producer runs it (OMN-23150).

The check subscribes to no topic. Its contract names the file that calls it, and a runtime tick
through the scheduled node that uses that file reads the declared consumers and appends a row.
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

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_overlay_drift_compute.adapters.file_source import (
    LocalFileSource,
)
from omnimarket.nodes.node_overlay_drift_compute.handlers.handler_overlay_drift_compute import (
    HandlerOverlayDriftCompute,
)
from omnimarket.nodes.node_overlay_drift_compute.tests.join_support import (
    HOOK_TEXT,
    NODE,
    OVERLAY_TEXT,
    RUN_AT,
    overlay_document,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

pytestmark = pytest.mark.unit

REPO = NODE.parents[3]
CALLER = "src/omnimarket/handlers/overlay_consumer_join_scheduled_tick.py"
SCHEDULED_NODE = "node_overlay_drift_compute_scheduled_effect"
RUNTIME_TICK = "onex.intent.platform.runtime-tick.v1"


def contract(node: str) -> dict[str, Any]:
    path = REPO / "src/omnimarket/nodes" / node / "contract.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def test_contract_declares_the_tick_producer_as_the_caller() -> None:
    dispatch = contract(NODE.name)["runtime_dispatch"]

    declared = ModelRuntimeDispatchTriggers.model_validate(dispatch).callers

    assert [caller.path for caller in declared] == [CALLER]
    assert NODE.name in (REPO / CALLER).read_text(encoding="utf-8")
    assert SCHEDULED_NODE in dispatch["external_trigger"]


@pytest.mark.parametrize(
    ("shell_default_gib", "mismatches"),
    [("3", 0), ("5", 1)],
)
def test_runtime_tick_through_the_declared_producer_runs_the_check(
    tmp_path: Path, shell_default_gib: str, mismatches: int
) -> None:
    scheduled = contract(SCHEDULED_NODE)
    assert RUNTIME_TICK in scheduled["event_bus"]["subscribe_topics"]
    declared = scheduled["handler"]
    handler_class = getattr(
        importlib.import_module(declared["module"]), declared["class"]
    )

    overlay_value = tmp_path / "overlay_value.yaml"
    overlay_value.write_text(OVERLAY_TEXT, encoding="utf-8")
    hook = tmp_path / "hook.sh"
    hook.write_text(
        HOOK_TEXT.replace(":-3}", f":-{shell_default_gib}}}"), encoding="utf-8"
    )
    for node, document in (
        (
            SCHEDULED_NODE,
            {"job_id": "join", "run_interval_seconds": 300, "grace_seconds": 60},
        ),
        (
            NODE.name,
            overlay_document(
                {
                    "$EXAMPLE_OVERLAY_FILE": str(overlay_value),
                    "$EXAMPLE_HOOK_FILE": str(hook),
                }
            ),
        ),
    ):
        (tmp_path / node).mkdir()
        (tmp_path / node / "overlay.yaml").write_text(
            yaml.safe_dump(document), encoding="utf-8"
        )

    ledger = InMemoryLedger()

    def build(
        overlay: Any, environ: Any, write: bool
    ) -> tuple[HandlerOverlayDriftCompute, str]:
        handler = HandlerOverlayDriftCompute(
            overlay=overlay,
            host="example-host",
            files=LocalFileSource(environ),
            environ=environ,
            appender=ledger,
            clock=lambda: RUN_AT,
        )
        return handler, "example-host"

    now = datetime(2026, 11, 8, 20, 40, tzinfo=UTC)
    event = handler_class(
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)},
        build=build,
        clock=lambda: now,
    ).handle(
        ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=now,
            correlation_id=uuid4(),
            scheduler_id="fixture",
            tick_interval_ms=1000,
        )
    )

    assert event is not None
    assert event.outcome == "completed", event.detail
    assert "consumers_checked=1" in event.detail
    assert f"mismatches={mismatches} " in event.detail
    assert len(ledger.lines) == 1
