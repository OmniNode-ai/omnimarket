# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection reader reads each topic by position, up to its end, and does not wait out a listen window (OMN-23391)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.floor_projection import (
    change_publication,
    fold_publications,
    load_bundle,
    projection_payload,
)
from omnimarket.handlers.floor_projection.snapshot_source import (
    BusPositionSnapshotSource,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.nodes.node_floor_projection_read_effect import (
    runtime_floor_projection_read as entry_point,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers import (
    handler_floor_projection_snapshot_read as position_read,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    NOW as WRITTEN,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    Broker,
)

NOW = datetime(2026, 11, 9, 22, 0, tzinfo=UTC)
TOPIC = "onex.snapshot.projection.floor-overlay-store-fleet.v1"


def _envelope(producer: str, as_of: datetime = NOW) -> bytes:
    return (
        ModelFloorProjectionEnvelope(
            projection_id="overlay_store_fleet",
            as_of=as_of,
            producer=producer,
            payload={"readings": {}},
        )
        .model_dump_json()
        .encode()
    )


class _Bus:
    """The bus object the opener hands out. A subscriber on it hears nothing that was published before it joined."""

    def __init__(self) -> None:
        self.subscribed: list[str] = []

    async def subscribe(self, topic: str, **_: Any) -> Any:
        self.subscribed.append(topic)

        async def stop() -> None:
            return None

        return stop


def test_what_the_topic_already_holds_is_read_without_a_listener_or_a_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = Broker({(TOPIC, 0): (7, [_envelope("h1", NOW - timedelta(seconds=60))])})
    bus = _Bus()

    @contextlib.asynccontextmanager
    async def open_bus(**_: Any) -> AsyncIterator[_Bus]:
        yield bus

    monkeypatch.setattr(position_read, "open_lane_bus", open_bus)
    monkeypatch.setattr(
        position_read,
        "bind_bus_record_reader",
        lambda _bus: KafkaBusRecordReader(broker.consumer),
    )
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "kafka",
            "kafka_bootstrap": "broker.invalid:9092",
            "read_window_s": 30.0,
            "projections": {"overlay_store_fleet": {"topic": TOPIC, "max_age_s": 900}},
        }
    )

    async def read() -> Any:
        # The broker double writes record n at n seconds after its own NOW.
        source = position_read.HandlerFloorProjectionSnapshotRead(
            overlay, {}, clock=lambda: WRITTEN
        )
        return await asyncio.wait_for(source.publications(TOPIC), 5)

    publications = asyncio.run(read())

    assert [
        ModelFloorProjectionEnvelope.model_validate_json(p).producer
        for p in publications
    ] == ["h1"]
    assert bus.subscribed == []


def test_a_key_written_again_counts_as_the_latest_arrival() -> None:
    """The fold gives a tie on ``as_of`` to the later arrival, so a rewritten key must move behind what came between."""

    def record(offset: int, key: bytes, value: bytes) -> ModelBusRecord:
        return ModelBusRecord(
            topic=TOPIC, partition=0, offset=offset, key=key, value=value
        )

    class Reader:
        async def read_to_end(self, topic: str) -> list[ModelBusRecord]:
            return [
                record(0, b"one", _envelope("first")),
                record(1, b"other", _envelope("between")),
                record(2, b"one", _envelope("rewritten")),
            ]

    @contextlib.asynccontextmanager
    async def open_bus() -> AsyncIterator[None]:
        yield None

    source = BusPositionSnapshotSource(
        open_bus=open_bus, reader_of=lambda _bus: Reader(), timeout_s=5
    )
    publications = asyncio.run(source.publications(TOPIC))

    newest = fold_publications(publications, "overlay_store_fleet").envelope
    assert newest is not None
    assert newest.producer == "rewritten"


class _Log:
    """One topic's records with the time each was written, read whole or from a time."""

    def __init__(self, written: list[tuple[datetime, bytes, bytes]]) -> None:
        self.written = written
        self.whole_reads = 0

    def _records(self, since: datetime | None) -> list[ModelBusRecord]:
        return [
            ModelBusRecord(topic=TOPIC, partition=0, offset=n, key=key, value=value)
            for n, (at, key, value) in enumerate(self.written)
            if since is None or at >= since
        ]

    async def read_to_end(self, topic: str) -> list[ModelBusRecord]:
        self.whole_reads += 1
        return self._records(None)

    async def read_since(self, topic: str, since: datetime) -> list[ModelBusRecord]:
        return self._records(since)


def _bounded_read(
    log: _Log,
    monkeypatch: pytest.MonkeyPatch,
    *,
    projections: dict[str, Any] | None = None,
) -> list[str]:
    """The producers a read through the node's own source gives, with the overlay's 900 s bound on the topic."""

    @contextlib.asynccontextmanager
    async def open_bus(**_: Any) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(position_read, "open_lane_bus", open_bus)
    monkeypatch.setattr(position_read, "bind_bus_record_reader", lambda _bus: log)
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "kafka",
            "kafka_bootstrap": "broker.invalid:9092",
            "read_window_s": 5.0,
            "projections": (
                projections
                if projections is not None
                else {"overlay_store_fleet": {"topic": TOPIC, "max_age_s": 900}}
            ),
        }
    )
    source = position_read.HandlerFloorProjectionSnapshotRead(
        overlay, {}, clock=lambda: NOW
    )
    return [
        ModelFloorProjectionEnvelope.model_validate_json(p).producer
        for p in asyncio.run(source.publications(TOPIC))
    ]


def test_a_read_starts_at_the_projections_own_bound_not_at_the_topics_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A topic that keeps every publication is read for the time the floor would take a publication from."""
    old, recent = NOW - timedelta(days=5), NOW - timedelta(seconds=60)
    log = _Log(
        [
            (old, b"old", _envelope("old", old)),
            (recent, b"new", _envelope("recent", recent)),
        ]
    )

    assert _bounded_read(log, monkeypatch) == ["recent"]
    assert log.whole_reads == 0


def test_a_read_takes_the_bound_of_the_projection_that_names_the_asked_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound comes from the projection naming the asked topic, not the first listed."""
    old, recent = NOW - timedelta(hours=1), NOW - timedelta(seconds=300)
    log = _Log(
        [
            (old, b"old", _envelope("old", old)),
            (recent, b"recent", _envelope("recent", recent)),
        ]
    )
    projections = {
        "owner_map": {
            "topic": "onex.snapshot.projection.floor-owner-map.v1",
            "max_age_s": 60,
        },
        "overlay_store_fleet": {"topic": TOPIC, "max_age_s": 900},
    }

    assert _bounded_read(log, monkeypatch, projections=projections) == ["recent"]
    assert log.whole_reads == 0


def test_changes_whose_full_copy_is_older_than_the_bound_read_the_whole_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, recent = NOW - timedelta(hours=1), NOW - timedelta(seconds=60)
    full = ModelFloorProjectionEnvelope(
        projection_id="overlay_store_fleet",
        as_of=old,
        producer="h1",
        payload={"rows": {"a": 1}},
    )
    change = change_publication(
        full.model_copy(update={"as_of": recent, "payload": {"rows": {"a": 2}}}),
        fold_publications([full.model_dump_json().encode()], "overlay_store_fleet"),
        full_copy_interval_s=7200,
        max_bytes=10_000,
    )
    assert change is not None
    log = _Log(
        [
            (old, b"full", full.model_dump_json().encode()),
            (recent, b"change-1", change.model_dump_json().encode()),
        ]
    )

    assert _bounded_read(log, monkeypatch) == ["h1", "h1"]
    assert log.whole_reads == 1


def test_the_entry_point_reads_the_topic_by_position_without_a_listener(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    broker = Broker(
        {
            (TOPIC, 0): (
                7,
                [_envelope("h1", datetime.now(UTC) - timedelta(seconds=60))],
            )
        }
    )
    bus = _Bus()
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(
        "bus: kafka\n"
        "kafka_bootstrap: broker.invalid:9092\n"
        "read_window_s: 0.5\n"
        "projections:\n"
        "  overlay_store_fleet:\n"
        f"    topic: {TOPIC}\n"
        "    max_age_s: 315360000\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_FLOOR_PROJECTION_OVERLAY", str(overlay_path))

    @contextlib.asynccontextmanager
    async def open_bus(**_: Any) -> AsyncIterator[_Bus]:
        yield bus

    monkeypatch.setattr(position_read, "open_lane_bus", open_bus)
    monkeypatch.setattr(entry_point, "open_lane_bus", open_bus)
    monkeypatch.setattr(
        position_read,
        "bind_bus_record_reader",
        lambda _bus: KafkaBusRecordReader(broker.consumer),
    )

    assert entry_point.main(["--home", str(tmp_path)]) == 0
    bundle = load_bundle(
        tmp_path / ".onex_state" / "floor-projection" / "projection-reads.json"
    )
    assert bundle is not None
    assert (
        projection_payload(bundle, "overlay_store_fleet", datetime.now(UTC)).producer
        == "h1"
    )
    assert bus.subscribed == []


def test_a_read_that_never_ends_stops_at_the_overlays_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NeverEnds:
        async def read_since(self, topic: str, since: datetime) -> list[ModelBusRecord]:
            await asyncio.Event().wait()
            return []

        async def read_to_end(self, topic: str) -> list[ModelBusRecord]:
            await asyncio.Event().wait()
            return []

    @contextlib.asynccontextmanager
    async def open_bus(**_: Any) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(position_read, "open_lane_bus", open_bus)
    monkeypatch.setattr(
        position_read, "bind_bus_record_reader", lambda _bus: NeverEnds()
    )
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "kafka",
            "kafka_bootstrap": "broker.invalid:9092",
            "read_window_s": 0.2,
            "projections": {"overlay_store_fleet": {"topic": TOPIC, "max_age_s": 900}},
        }
    )

    async def check() -> None:
        task = asyncio.create_task(
            position_read.HandlerFloorProjectionSnapshotRead(
                overlay, {}, clock=lambda: NOW
            ).publications(TOPIC)
        )
        done, _ = await asyncio.wait({task}, timeout=5)
        if not done:
            task.cancel()
        assert done, "the read has no limit"
        with pytest.raises(TimeoutError):
            task.result()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("kafka_bootstrap", "expected_lane", "expected_bootstrap"),
    [
        ("broker.invalid:9092", None, "broker.invalid:9092"),
        (None, "lane-a", None),
    ],
)
def test_the_read_opens_the_broker_the_overlay_names(
    monkeypatch: pytest.MonkeyPatch,
    kafka_bootstrap: str | None,
    expected_lane: str | None,
    expected_bootstrap: str | None,
) -> None:
    broker = Broker({(TOPIC, 0): (7, [_envelope("h1", NOW - timedelta(seconds=60))])})
    recorded: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def open_bus(**kwargs: Any) -> AsyncIterator[None]:
        recorded.update(kwargs)
        yield None

    monkeypatch.setattr(position_read, "open_lane_bus", open_bus)
    monkeypatch.setattr(
        position_read,
        "bind_bus_record_reader",
        lambda _bus: KafkaBusRecordReader(broker.consumer),
    )
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "kafka",
            "bus_lane": "lane-a",
            "kafka_bootstrap": kafka_bootstrap,
            "read_window_s": 5.0,
            "projections": {"overlay_store_fleet": {"topic": TOPIC, "max_age_s": 900}},
        }
    )
    source = position_read.HandlerFloorProjectionSnapshotRead(
        overlay, {}, clock=lambda: WRITTEN
    )
    asyncio.run(source.publications(TOPIC))

    assert recorded["bus"] == "kafka"
    assert recorded["lane"] == expected_lane
    assert recorded["kafka_bootstrap"] == expected_bootstrap
