# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two deadlines, joined end to end on a virtual clock (OMN-25548).

The real ``PublisherHttps`` with the committed proof overlay posts a largest-legal batch through
``httpx.ASGITransport`` to the real door application with the committed lab overlay. The record publisher confirms
each record one tick inside the door's confirm bound, so the batch takes almost the door's whole worst case. Only
the door's verification key is replaced: the committed key's private half does not exist.
"""

from __future__ import annotations

import copy

import httpx
import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import (
    BatchIngestApp,
    OverlayBindings,
    mount_ceiling,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelPublishOutcome,
    ModelWireRecord,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.models.model_https_event_bus import (
    ModelHttpsEventBus,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.overlay import (
    ModelRuntimeBusForwardOverlay,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.publishers.publisher_https import (
    PublisherHttps,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import mint, overlay_document
from tests.nodes.node_gateway_batch_ingest_effect.overlay_files import (
    CLIENT_PROOF_OVERLAY,
    DOOR_OVERLAY,
    load_document,
)

pytestmark = pytest.mark.unit

_TICK_SECONDS = 0.001
_URL = "https://door.example.invalid/v1/gateway/batch-ingest"


class VirtualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class SlowPublisher:
    """Confirms every record, each one tick inside the door's confirm bound of virtual time."""

    def __init__(self, clock: VirtualClock, overlay: ModelBatchIngestOverlay) -> None:
        self._clock = clock
        self._wait = overlay.kafka.message_timeout_ms / 1000 + 1.0 - _TICK_SECONDS
        self.message_max_bytes = overlay.kafka.producer_max_request_bytes
        self.published: list[ModelWireRecord] = []

    async def publish(self, record: ModelWireRecord) -> ModelPublishOutcome:
        self._clock.sleep(self._wait)
        self.published.append(record)
        return ModelPublishOutcome(status="published")


def test_control_the_virtual_clock_advances_by_the_door_confirm_bound() -> None:
    """Runs with no documents directory: the publisher double costs the confirm bound less one tick for each record."""
    clock = VirtualClock()
    overlay = ModelBatchIngestOverlay.model_validate(overlay_document())
    assert SlowPublisher(clock, overlay)._wait == pytest.approx(2.0 - _TICK_SECONDS)


@pytest.mark.overlay_documents
def test_deadline_join_a_largest_legal_batch_is_accepted_inside_the_request_timeout() -> (
    None
):
    client = ModelRuntimeBusForwardOverlay.model_validate(
        load_document(CLIENT_PROOF_OVERLAY)
    )
    bus = client.event_bus
    assert isinstance(bus, ModelHttpsEventBus)
    door_document = load_document(DOOR_OVERLAY)
    # The lab key of the test fakes stands in for the committed one; issuer and every bound stay as committed.
    door_document["claims"]["jwks_keys"] = overlay_document()["claims"]["jwks_keys"]
    door = ModelBatchIngestOverlay.model_validate(door_document)
    clock = VirtualClock()
    publisher = SlowPublisher(clock, door)
    prefix, ceiling = mount_ceiling()
    app = BatchIngestApp(
        overlay=door,
        claims=LabJwksClaims(door.claims),
        bindings=OverlayBindings(door),
        publisher=publisher,
        path_prefix=prefix,
        mount_max_body_bytes=ceiling,
    )
    tenant = door.tenants[0]
    bearer = mint(
        tenant_id=tenant.tenant_id, slug=tenant.tenant_slug, issuer=door.claims.issuer
    )
    sender = PublisherHttps(
        bus,
        url=_URL,
        token=bearer,
        transport_factory=lambda: httpx.ASGITransport(app=app),
        clock=clock,
        sleep=clock.sleep,
    )
    headers = {
        f"{index:02d}".ljust(bus.max_header_name_chars, "h"): "v"
        * bus.max_header_value_chars
        for index in range(bus.max_record_headers)
    }
    topic = door.topics[0].topic
    for index in range(bus.max_batch_records):
        sender.publish(
            topic,
            f"{index}".ljust(bus.max_key_bytes, "k").encode(),
            b"v" * bus.max_value_bytes,
            headers,
        )

    unconfirmed = sender.flush(client.flush_timeout_seconds)

    assert (unconfirmed, sender.failure_detail()) == (0, None)
    assert len(publisher.published) == bus.max_batch_records
    worst = bus.max_batch_records * (door.kafka.message_timeout_ms / 1000 + 1.0)
    assert worst - 1 < clock.now < bus.request_timeout_seconds


@pytest.mark.overlay_documents
def test_deadline_join_a_request_timeout_of_the_bare_product_does_not_load() -> None:
    client = copy.deepcopy(load_document(CLIENT_PROOF_OVERLAY))
    bus = client["event_bus"]
    bus["request_margin_seconds"] = 0
    bus["request_timeout_seconds"] = (
        bus["max_batch_records"] * bus["door_record_confirm_timeout_seconds"]
    )
    with pytest.raises(ValidationError, match="request_timeout_seconds"):
        ModelRuntimeBusForwardOverlay.model_validate(client)
