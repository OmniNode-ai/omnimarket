# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28138: the run-trace projection can run inside a folded dev-bus runtime.

Read live on the lab dev bus 2026-12-21: ``onex.evt.omnimarket.delegation-run-step.v1`` is written
(newest step 19:11:14Z) and no consumer group on that broker names it, so ``public.run_trace`` holds
no rows and every run page says no steps are recorded. The dev-bus runtimes run their projection
writers folded into one process through a ``RuntimeProjectionWriter`` adapter (the savings node is
the shape), and the run-trace node had only its standalone runner, with no topic route in its
contract, so no folded runtime could attach it.

Failure modes each test is written against:

* the node has no adapter, so a folded runtime cannot run it (adapter shape);
* the contract routes no topic to an adapter, so auto-wiring attaches nothing (route);
* the adapter reads no delivery coordinates, so every snapshot delta carries a fixed offset and is
  dropped as a replay (coordinates);
* the adapter hands the runner a changed key on redelivery, so a replayed step is stored twice
  (redelivery).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.models.model_projection_delivery_context_error import (
    ProjectionDeliveryContextMissingError,
)
from omnimarket.nodes.node_projection_run_trace.handlers.handler_run_trace_writer import (
    RunTraceProjectionWriter,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).parent.parent / "src/omnimarket/nodes/node_projection_run_trace"
)
CONTRACT_PATH = NODE_DIR / "contract.yaml"
STEP_TOPIC = "onex.evt.omnimarket.delegation-run-step.v1"
ADAPTER_MODULE = "omnimarket.nodes.node_projection_run_trace.runtime_writer"


def _adapter() -> type[RuntimeProjectionWriter]:
    import importlib

    module = importlib.import_module(ADAPTER_MODULE)
    klass = module.RunTraceRuntimeWriter
    assert isinstance(klass, type)
    return klass


def test_runtime_writer_adapter_runs_the_runner_in_process() -> None:
    adapter = _adapter()
    assert issubclass(adapter, RuntimeProjectionWriter)
    assert adapter.runner_type is RunTraceProjectionWriter
    assert adapter.onex_runtime_inprocess_dispatch is True
    # The runner itself stays standalone (OMN-19972): only the adapter is dispatched in-process.
    assert (
        getattr(RunTraceProjectionWriter, "onex_runtime_inprocess_dispatch", False)
        is False
    )


def test_runtime_writer_route_names_the_step_topic_and_the_adapter() -> None:
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    handlers = contract["handler_routing"]["handlers"]
    assert len(handlers) == 1
    entry = handlers[0]
    assert entry["topic"] == STEP_TOPIC
    assert entry["message_category"] == "event"
    assert entry["handler"]["name"] == "RunTraceRuntimeWriter"
    assert entry["handler"]["module"] == ADAPTER_MODULE
    assert entry["handler_module"] == ADAPTER_MODULE
    # The route and the subscription are one topic.
    assert contract["event_bus"]["subscribe_topics"] == [STEP_TOPIC]
    assert contract["runtime_profiles"] == ["projection-writer-run-trace"]


class _RecordingRunner(RunTraceProjectionWriter):
    """The real runner with its write replaced by a record of what it was handed."""

    seen: ClassVar[list[tuple[str, dict[str, Any], MessageMeta]]] = []

    async def project_runtime_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        self.seen.append((topic, data, meta))
        return True

    async def close_runtime_resources(self) -> None:
        return None


def _delivery(offset: int, correlation_id: str) -> dict[str, Any]:
    return {
        "tenant_id": "820272f9-4aaf-5add-a2df-0af942852ab2",
        "correlation_id": correlation_id,
        "step_sequence": 3,
        "step_kind": "provider_call",
        "started_at": "2026-12-21T19:11:02.935568Z",
        "duration_ms": 11663,
        "outcome": "succeeded",
        "backend_id": "local-muse-glimmer",
        "model_id": "Muse-Glimmer-1.5-30B",
        "attempt_number": 1,
        "candidates": [],
        "_partition": 0,
        "_offset": offset,
        "_topic": STEP_TOPIC,
    }


def test_runtime_writer_hands_the_runner_the_deliverys_own_coordinates() -> None:
    _RecordingRunner.seen.clear()

    class Adapter(_adapter()):  # type: ignore[misc]
        runner_type = _RecordingRunner

    writer = Adapter()
    try:
        assert writer.handle(_delivery(218281, str(uuid4()))) == {"projected": True}
    finally:
        writer.close()
    ((topic, _data, meta),) = _RecordingRunner.seen
    assert topic == STEP_TOPIC
    assert (meta.topic, meta.partition, meta.offset) == (STEP_TOPIC, 0, 218281)


def test_runtime_writer_redelivery_reaches_the_runner_with_the_same_key_and_its_own_offset() -> (
    None
):
    _RecordingRunner.seen.clear()

    class Adapter(_adapter()):  # type: ignore[misc]
        runner_type = _RecordingRunner

    run = str(uuid4())
    writer = Adapter()
    try:
        writer.handle(_delivery(10, run))
        writer.handle(_delivery(11, run))
    finally:
        writer.close()
    first, second = _RecordingRunner.seen
    key = ("tenant_id", "correlation_id", "step_sequence")
    # The same (tenant, run, sequence) key arrives twice; the runner's insert on that key writes the
    # row once (tests/test_omn19987_run_trace.py), so the adapter must not alter the key.
    assert {k: first[1][k] for k in key} == {k: second[1][k] for k in key}
    assert (first[2].offset, second[2].offset) == (10, 11)


def test_runtime_writer_refuses_a_delivery_without_coordinates() -> None:
    writer = _adapter()()
    request = _delivery(1, str(uuid4()))
    del request["_offset"]
    with pytest.raises(ProjectionDeliveryContextMissingError):
        writer.handle(request)
