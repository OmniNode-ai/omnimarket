# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two seams of the cloud ingest first slice, each with a test that fails when either side changes shape (OMN-25549).

Seam 1, sender to door: the real ``PublisherHttps`` posts the headers a runtime-local run really records (core's
``ModelEventHeaders`` as the local bus sets it, ten names, none of them the contract's
``message-id``) to the real door application, which admits the record, derives the shared event id and stamps it. The first
lab run (2026-12-06) refused every event at the sender because the proof overlay allowed 8 headers and the recorded event
carries 10; no test held the recorded shape against a sender limit, so this one does.

Seam 2, door to bus: the real ``KafkaConfirmingPublisher`` hands the broker's producer exactly the wire record the door built,
and the stamps the lab reader validates (``message-id`` equal to the event id, the tenant id and slug, the door name) are the
only headers added to the sender's own, after them and in that order.
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

import httpx
import pytest
import yaml
from omnibase_core.models.contracts.model_ingest_contract import compute_event_id
from omnibase_core.models.event_bus.model_event_headers import ModelEventHeaders

from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import (
    BatchIngestApp,
    OverlayBindings,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.kafka_publisher import (
    KafkaConfirmingPublisher,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.overlay import (
    ModelRuntimeBusForwardOverlay,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.protocols import (
    PublisherRefusedError,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    MOUNT_CEILING,
    PREFIX,
    T1,
    TOPIC_A,
    make_app,
    make_overlay,
    mint,
)
from tests.unit.nodes.node_runtime_bus_forward_effect.https_test_door import overlay
from tests.unit.nodes.node_runtime_bus_forward_effect.test_publisher_https import (
    publisher,
)

pytestmark = pytest.mark.unit

# What the h053 reader of the lab proof validates on every copy it selects; the door appends exactly these, in this order.
LAB_READER_STAMPS = (
    "message-id",
    "onex-tenant-id",
    "onex-tenant-slug",
    "onex-ingest-door",
)
VALUE = b'{"correlation_id":"0e3225ea-6955-4ae4-8e66-1fe66e73c166","verdict":"ok"}'


def recorded_headers() -> dict[str, str]:
    """The header names and string values a runtime-local run records for one event: core's own header model, set as the local bus sets it."""
    model = ModelEventHeaders(
        timestamp=datetime.now(UTC),
        source="local.runtime-local",
        event_type=TOPIC_A,
    )
    return {
        name: str(value) for name, value in model.model_dump(exclude_none=True).items()
    }


def door_limits(headers: int) -> dict[str, object]:
    return {
        "max_record_headers": headers,
        "max_header_value_chars": 128,
        "max_header_bytes": 4096,
        "max_authorization_bytes": 4096,
    }


def sender_to(app: BatchIngestApp, **bus: object) -> Any:
    limits: dict[str, object] = {
        "max_record_headers": 16,
        "max_header_value_chars": 128,
        "max_authorization_bytes": 4096,
        "max_event_bytes": 2048,
        **bus,
    }

    def transport() -> httpx.AsyncBaseTransport:
        return httpx.ASGITransport(app=app)

    return publisher(
        overlay(**limits),
        url=f"https://door.example.invalid{PREFIX}",
        token=mint(),
        transport_factory=transport,
    )


def test_the_recorded_event_shape_is_ten_headers_none_of_them_the_identity_header() -> (
    None
):
    """The control: the shape the two sides are held to. A core that adds or renames a header changes this and the limits below."""
    headers = recorded_headers()
    assert len(headers) == 10
    assert "message-id" not in headers
    assert "message_id" in headers


def shipped_https_example() -> ModelRuntimeBusForwardOverlay:
    """The HTTPS block of the sender's shipped example overlay (commented there beside the Kafka block), uncommented."""
    text = (
        files("omnimarket.nodes")
        .joinpath("node_runtime_bus_forward_effect", "overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    block = text.split("# HTTPS example.", maxsplit=1)[1].split("\n", maxsplit=1)[1]
    lines = [line[2:] if line.startswith("# ") else line for line in block.splitlines()]
    return ModelRuntimeBusForwardOverlay.model_validate(
        yaml.safe_load("\n".join(lines))
    )


def test_the_shipped_sender_example_overlay_admits_a_recorded_event_through_the_real_door() -> (
    None
):
    """Red at the merge base, where the example allowed 6 headers of 32 characters against a recorded 10 of up to 51."""
    app, fake = make_app(make_overlay(**door_limits(16)))
    example = shipped_https_example()
    assert example.event_bus.type == "https"
    sender = publisher(
        example,
        url=f"https://door.example.invalid{PREFIX}",
        token=mint(),
        transport_factory=lambda: httpx.ASGITransport(app=app),
    )
    sender.publish(TOPIC_A, None, VALUE, recorded_headers())
    assert sender.flush(30.0) == 0, sender.failure_detail()
    assert len(fake.calls) == 1


def test_a_recorded_event_goes_from_the_real_sender_through_the_real_door_with_the_shared_event_id() -> (
    None
):
    app, fake = make_app(make_overlay(**door_limits(16)))
    headers = recorded_headers()
    sender = sender_to(app)
    sender.publish(TOPIC_A, None, VALUE, headers)
    assert sender.flush(30.0) == 0, sender.failure_detail()

    assert len(fake.calls) == 1
    wire = fake.calls[0]
    event_id = compute_event_id(
        TOPIC_A, None, VALUE, [(name, text.encode()) for name, text in headers.items()]
    )
    assert wire.event_id == event_id
    assert wire.topic == f"tenant-a.{TOPIC_A}"
    assert wire.key is None
    assert wire.value == VALUE
    sent = [(name.lower(), text.encode()) for name, text in headers.items()]
    assert list(wire.headers[: len(sent)]) == sent
    stamps = wire.headers[len(sent) :]
    assert tuple(name for name, _ in stamps) == LAB_READER_STAMPS
    assert dict(stamps) == {
        "message-id": event_id.encode(),
        "onex-tenant-id": T1.encode(),
        "onex-tenant-slug": b"a",
        "onex-ingest-door": b"gateway-batch-ingest",
    }


def test_a_sender_limit_below_the_recorded_header_count_refuses_the_event_before_any_request() -> (
    None
):
    """The falsifier of the first lab run: a sender that allows fewer headers than the recorded event carries sends nothing."""
    app, fake = make_app(make_overlay(**door_limits(16)))
    sender = sender_to(app, max_record_headers=len(recorded_headers()) - 1)
    with pytest.raises(PublisherRefusedError, match="headers exceeds"):
        sender.publish(TOPIC_A, None, VALUE, recorded_headers())
    assert fake.calls == []


def test_a_door_limit_below_the_recorded_header_count_refuses_the_batch_and_publishes_nothing() -> (
    None
):
    app, fake = make_app(make_overlay(**door_limits(len(recorded_headers()) - 1)))
    sender = sender_to(app)
    sender.publish(TOPIC_A, None, VALUE, recorded_headers())
    assert sender.flush(30.0) == 1
    assert "422" in (sender.failure_detail() or "")
    assert fake.calls == []


class RecordingProducer:
    """The confluent-kafka producer's three calls the door makes; every delivery reports success."""

    def __init__(self) -> None:
        self.produced: list[dict[str, Any]] = []

    def produce(self, topic: str, **kwargs: Any) -> None:
        self.produced.append({"topic": topic, **kwargs})
        kwargs["on_delivery"](None, object())

    def poll(self, timeout: float) -> int:
        return 0

    def flush(self, timeout: float) -> int:
        return 0


def test_the_door_hands_the_producer_exactly_the_wire_record_and_the_reader_stamps() -> (
    None
):
    overlay_model = make_overlay(**door_limits(16))
    producer = RecordingProducer()
    app = BatchIngestApp(
        overlay=overlay_model,
        claims=LabJwksClaims(overlay_model.claims),
        bindings=OverlayBindings(overlay_model),
        publisher=KafkaConfirmingPublisher(
            producer,
            message_max_bytes=overlay_model.kafka.producer_max_request_bytes,
            confirm_timeout_s=1.0,
        ),
        path_prefix=PREFIX,
        mount_max_body_bytes=MOUNT_CEILING,
    )
    headers = recorded_headers()
    sender = sender_to(app)
    sender.publish(TOPIC_A, None, VALUE, headers)
    assert sender.flush(30.0) == 0, sender.failure_detail()

    assert len(producer.produced) == 1
    call = producer.produced[0]
    event_id = compute_event_id(
        TOPIC_A, None, VALUE, [(name, text.encode()) for name, text in headers.items()]
    )
    assert call["topic"] == f"tenant-a.{TOPIC_A}"
    assert call["key"] is None
    assert call["value"] == VALUE
    names = [name for name, _ in call["headers"]]
    assert names[-4:] == list(LAB_READER_STAMPS)
    assert dict(call["headers"])["message-id"] == event_id.encode()
    assert names[:-4] == [name.lower() for name in headers]
