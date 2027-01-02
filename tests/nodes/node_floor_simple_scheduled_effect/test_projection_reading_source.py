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
from omnibase_infra.event_bus import kafka_transport
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_17a import (
    ModelFloorSimpleInput,
    ModelFloorSimpleOverlay,
)
from omnimarket.models.floor_17a.model_floor_document_event import (
    ModelFloorScheduleOverlay,
    ModelFloorSimpleDocumentEvent,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.work_state_projection.model_work_item import ModelWorkItem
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
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import Broker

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


# The entry the work-state publisher writes when it could not read its ledger source.
LEDGER_UNREAD = "ledger:ledger-route-unconfigured"


def published(as_of: datetime, unread: tuple[str, ...] = ()) -> dict[str, list[bytes]]:
    """A work-state publication. An unread ledger source carries no lane rows; any other unread entry keeps them."""
    rows = () if LEDGER_UNREAD in unread else (*ROWS, PIECE_LANE)
    result = project(*rows).model_copy(update={"unread": unread})
    envelope = ModelFloorProjectionEnvelope(
        projection_id="work_state",
        as_of=as_of,
        producer="node_work_state_projection_effect",
        payload=result.model_dump(mode="json"),
    )
    return {WORK_STATE_TOPIC: [envelope.model_dump_json().encode("utf-8")]}


READER_OVERLAY_FILE = ROOT / "node_floor_projection_read_effect/overlay.example.yaml"


def handler(
    event_bus: object | None = None, overlay: ModelFloorSimpleOverlay | None = None
) -> HandlerFloorSimpleScheduled:
    return HandlerFloorSimpleScheduled(
        schedule=ModelFloorScheduleOverlay(
            run_interval_seconds=60,
            reading_source="projection",
            floor_overlay_id="node_floor_simple_compute",
        ),
        floor_overlay=overlay or floor_overlay(),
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


def judged_overlay() -> ModelFloorSimpleOverlay:
    base = floor_overlay().model_dump(mode="json")
    base["causes"]["owner_inputs"] = {
        "owner_map_source": "overlay-store",
        "lanes_max_age_s": 900,
    }
    return ModelFloorSimpleOverlay.model_validate(base)


def tick_over_bus(
    monkeypatch: pytest.MonkeyPatch,
    as_of: datetime,
    overlay: ModelFloorSimpleOverlay | None = None,
    unread: tuple[str, ...] = (),
) -> ModelFloorSimpleDocumentEvent:
    """One tick through the binding a deployed runtime takes: the handler is given the runtime's Kafka bus and reads it
    by position with the real reader. Only the broker behind the offset consumer is a stand-in."""
    broker = Broker(
        {
            (apply_topic_namespace(WORK_STATE_TOPIC), 0): (
                0,
                published(as_of, unread)[WORK_STATE_TOPIC],
            )
        }
    )
    logins: list[object] = []

    def consumer(config: object) -> object:
        logins.append(config)
        return broker.consumer()

    monkeypatch.setattr(kafka_transport, "create_offset_consumer", consumer)
    bus = EventBusKafka(
        config=ModelKafkaEventBusConfig(bootstrap_servers="h1:9092", environment="test")
    )
    event = asyncio.run(handler(event_bus=bus, overlay=overlay).handle(tick()))
    # The runtime's own login was used, and every consumer the read opened was closed.
    assert logins
    assert all(config is bus.config for config in logins)
    assert broker.opened == broker.closed > 0
    assert event is not None
    return event


@pytest.mark.parametrize("judged", [False, True])
def test_over_the_bus_an_old_projection_reads_owner_unknown(
    monkeypatch: pytest.MonkeyPatch, judged: bool
) -> None:
    bound = READER_OVERLAY.projections["work_state"].max_age_s
    document = tick_over_bus(
        monkeypatch,
        T0 - timedelta(seconds=bound + 1),
        judged_overlay() if judged else None,
    ).document
    row = next(c for c in document.causes if c.id == "piece:17")
    assert row.lanes == ()
    assert row.owner_state == "unknown"
    assert f"{bound + 1}s old" in row.owner_note
    assert all(c.owner_state != "unowned" for c in document.causes)
    assert "Nobody is on it" not in document.subline
    assert "nobody on" not in document.sentence


def test_over_the_bus_a_fresh_projection_is_a_read_lane_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = tick_over_bus(
        monkeypatch, T0 - timedelta(seconds=30), judged_overlay()
    ).document
    row = next(c for c in document.causes if c.id == "piece:17")
    assert row.lanes == ("piece-lane",)
    assert row.owner_state == "owned"
    assert document.owner_inputs is not None
    assert document.owner_inputs.lanes_age_s == 30
    assert "lane list" not in document.owner_inputs.reason


def test_over_the_bus_a_fresh_projection_without_judgment_reads_unowned_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: a lane list that was read still says nobody is on a row with no lane."""
    document = tick_over_bus(monkeypatch, T0 - timedelta(seconds=30)).document
    assert document.owner_inputs is None
    assert any(c.owner_state == "unowned" for c in document.causes)


@pytest.mark.parametrize("judged", [False, True])
def test_over_the_bus_an_unread_ledger_is_an_unread_lane_list(
    monkeypatch: pytest.MonkeyPatch, judged: bool
) -> None:
    """The publication is fresh and holds no lane because its ledger source was not read: unknown, never unowned."""
    document = tick_over_bus(
        monkeypatch,
        T0 - timedelta(seconds=30),
        judged_overlay() if judged else None,
        unread=(LEDGER_UNREAD,),
    ).document
    row = next(c for c in document.causes if c.id == "piece:17")
    assert row.lanes == ()
    assert row.owner_state == "unknown"
    assert "lane list unreadable" in row.owner_note
    assert "ledger" in row.owner_note
    assert all(c.owner_state != "unowned" for c in document.causes)
    assert any(c.id == "source:lane_list" for c in document.causes)
    assert "Nobody is on it" not in document.subline
    assert "nobody on" not in document.sentence


def test_over_the_bus_another_unread_source_leaves_the_lane_list_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other way: the ledger was read, so its lanes show and an unread receipts source does not hide them."""
    document = tick_over_bus(
        monkeypatch,
        T0 - timedelta(seconds=30),
        judged_overlay(),
        unread=("receipts:not-read",),
    ).document
    row = next(c for c in document.causes if c.id == "piece:17")
    assert row.lanes == ("piece-lane",)
    assert row.owner_state == "owned"
    assert all(c.id != "source:lane_list" for c in document.causes)


def test_an_unread_ledger_gives_no_delegation_tickets_to_call_idle() -> None:
    base = floor_overlay().model_dump(mode="json")
    base["causes"]["delegation_idle"] = {
        "title": "Delegation work is idle",
        "epics": ["OMN-1"],
        "operator_assignees": ["operator"],
    }
    overlay = ModelFloorSimpleOverlay.model_validate(base)
    result = project().model_copy(
        update={
            "unread": (LEDGER_UNREAD,),
            "items": (
                ModelWorkItem.model_validate(
                    {
                        "key": "ticket:OMN-2",
                        "kind": "ticket",
                        "ticket": "OMN-2",
                        "title": "a delegation ticket",
                        "state": "available",
                        "reason": "can start",
                        "scope": "in_scope",
                        "criterion": "true",
                        "parent": "OMN-1",
                        "assignee": "operator",
                    }
                ),
            ),
        }
    )
    envelope = ModelFloorProjectionEnvelope(
        projection_id="work_state",
        as_of=T0,
        producer="node_work_state_projection_effect",
        payload=result.model_dump(mode="json"),
    )
    held = {WORK_STATE_TOPIC: [envelope.model_dump_json().encode("utf-8")]}
    found = asyncio.run(
        handler()._read_projections(
            T0, overlay, READER_OVERLAY, InMemorySnapshotSource(held)
        )
    )
    assert found.delegation_tickets is None
    assert found.sources_read["delegation_tickets"] is False
    assert found.lane_list_read_at is None
