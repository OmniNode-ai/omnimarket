# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled floor takes its lane list and integration list from bus projections (OMN-23391).

No registry home and no producer file is given: what the document holds comes off the snapshot topics. A projection older
than its bound reads unknown and no lane is drawn from it.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_17a import ModelFloorSimpleInput
from omnimarket.models.floor_17a.model_floor_document_event import (
    ModelFloorScheduleOverlay,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.nodes.node_floor_simple_scheduled_effect.handlers import (
    handler_floor_simple_scheduled as handler_module,
)
from omnimarket.nodes.node_floor_simple_scheduled_effect.handlers.handler_floor_simple_scheduled import (
    HandlerFloorSimpleScheduled,
)
from tests.nodes.node_floor_page_api_effect.support import floor_overlay
from tests.nodes.node_floor_simple_effect.test_work_state_lanes_floor_simple import (
    ROWS,
    claim,
    project,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
T0 = datetime(2026, 11, 8, 23, 30, tzinfo=UTC)
READER_OVERLAY = ModelFloorProjectionReadOverlay.model_validate(
    yaml.safe_load(
        (ROOT / "node_floor_projection_read_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
)
WORK_STATE_TOPIC = READER_OVERLAY.projections["work_state"].topic


# A lane that names a row the document draws with no file input at all.
PIECE_LANE = claim("piece-lane", 3, " | cause=piece:17")


def published(as_of: datetime) -> dict[str, list[bytes]]:
    envelope = ModelFloorProjectionEnvelope(
        projection_id="work_state",
        as_of=as_of,
        producer="node_work_state_projection_effect",
        payload=project(*ROWS, PIECE_LANE).model_dump(mode="json"),
    )
    return {WORK_STATE_TOPIC: [envelope.model_dump_json().encode("utf-8")]}


READER_OVERLAY_FILE = ROOT / "node_floor_projection_read_effect/overlay.example.yaml"


def handler(event_bus: object | None = None) -> HandlerFloorSimpleScheduled:
    return HandlerFloorSimpleScheduled(
        schedule=ModelFloorScheduleOverlay(
            run_interval_seconds=60,
            reading_source="projection",
            floor_overlay_id="node_floor_simple_compute",
        ),
        floor_overlay=floor_overlay(),
        environ={"ONEX_FLOOR_PROJECTION_OVERLAY": str(READER_OVERLAY_FILE)},
        event_bus=event_bus,
    )


def read(held: dict[str, list[bytes]]) -> ModelFloorSimpleInput:
    return asyncio.run(
        handler()._read_projections(
            T0, floor_overlay(), READER_OVERLAY, InMemorySnapshotSource(held)
        )
    )


def tick() -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=T0,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=T0,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


def test_golden_a_fresh_work_state_projection_fills_the_lane_list() -> None:
    found = read(published(T0 - timedelta(seconds=30)))
    assert {"cause-lane", "owns-lane"} <= {lane.lane for lane in found.lanes}
    assert found.sources_read["work_state_projection"] is True


def test_error_a_projection_older_than_its_bound_reads_unknown() -> None:
    bound = READER_OVERLAY.projections["work_state"].max_age_s
    found = read(published(T0 - timedelta(seconds=bound + 1)))
    assert found.lanes == ()
    assert found.sources_read["work_state_projection"] is False


def test_error_empty_topics_read_unknown_and_every_other_input_stays_unread() -> None:
    found = read({})
    assert found.sources_read["work_state_projection"] is False
    assert found.integration is not None
    assert found.integration.status == "unread"
    assert found.open_prs is None
    assert found.lab is None


def test_golden_the_handler_computes_the_document_from_the_projection_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[object] = []

    def held(**kwargs: object) -> InMemorySnapshotSource:
        opened.append(kwargs["timeout_s"])
        return InMemorySnapshotSource(published(T0))

    monkeypatch.setattr(handler_module, "BusPositionSnapshotSource", held)
    event = asyncio.run(handler(event_bus=object()).handle(tick()))
    assert opened == [READER_OVERLAY.read_window_s]
    assert event is not None
    row = next(c for c in event.document.causes if c.id == "piece:17")
    assert row.lanes == ("piece-lane",)


def test_error_the_projection_source_with_no_bus_refuses_and_emits_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("ERROR"):
        assert asyncio.run(handler().handle(tick())) is None
    assert [r for r in caplog.records if r.levelname == "ERROR"]


def test_the_resolver_can_inject_the_runtime_bus() -> None:
    parameter = inspect.signature(HandlerFloorSimpleScheduled).parameters["event_bus"]
    assert parameter.default is inspect.Parameter.empty


def test_the_contract_declares_every_topic_the_source_reads() -> None:
    contract = yaml.safe_load(
        (ROOT / "node_floor_simple_scheduled_effect/contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    declared = set(contract["snapshot_reads"])
    assert declared == {
        READER_OVERLAY.projections[name].topic for name in ("work_state", "integration")
    }
