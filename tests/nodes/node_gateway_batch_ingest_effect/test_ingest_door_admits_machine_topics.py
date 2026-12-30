# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28206: the door admits what a customer's machine sends: its heartbeat and both inference response terminals.

The batch is built and posted by the forwarder's own HTTPS ingest leg from omnibase_infra, with an attach token of the
sign-in issuer, so the sender and the door are held to each other. The record's topics come from the shipped example.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import yaml
from omnibase_infra.nodes.node_bus_forwarder_effect.models import (
    ModelGatewayHttpsIngestConfig,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_https_ingest import (
    NodeGatewayHttpsIngest,
)

from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import create_app
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    PREFIX,
    T1,
    FakePublisher,
    mint_attach,
    overlay_document,
    served_key_set,
    sign_in_claims_document,
)

pytestmark = pytest.mark.unit

HEARTBEAT = "onex.evt.omnibase-infra.gateway-heartbeat.v1"
RESPONSE = "onex.evt.omnibase-infra.inference-response.v1"
RESPONSE_FAILED = "onex.evt.omnibase-infra.inference-response-failed.v1"
MACHINE_TOPICS = (HEARTBEAT, RESPONSE, RESPONSE_FAILED)
NODE_DIR = (
    Path(__file__).parents[3] / "src/omnimarket/nodes/node_gateway_batch_ingest_effect"
)


def _yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_forwarder_sends_these_three_topics() -> None:
    contract = yaml.safe_load(
        resources.files("omnibase_infra.nodes.node_bus_forwarder_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    outbound = contract["config"]["gateway_forwarder"]["mirror_topics"]["outbound"]
    assert set(MACHINE_TOPICS) <= set(outbound)


def test_contract_declares_the_heartbeat_as_it_declares_the_response() -> None:
    contract = _yaml(NODE_DIR / "contract.yaml")
    assert HEARTBEAT in contract["event_bus"]["publish_topics"]
    assert HEARTBEAT in {e["topic"] for e in contract["published_events"]}
    grants = {
        (g["name"], g["operation"])
        for entry in contract["broker_acl_grants"]
        for g in entry["grants"]
    }
    assert {(HEARTBEAT, "WRITE"), (HEARTBEAT, "DESCRIBE")} <= grants


def test_the_overlay_example_loads_with_a_second_verifier() -> None:
    overlay = ModelBatchIngestOverlay.model_validate(
        _yaml(NODE_DIR / "overlay.example.yaml")
    )
    assert set(MACHINE_TOPICS) <= {entry.topic for entry in overlay.topics}
    assert overlay.sign_in_claims is not None
    assert overlay.sign_in_claims.issuer != overlay.claims.issuer


async def test_one_batch_from_the_forwarder_carries_all_three_topics() -> None:
    document = _yaml(NODE_DIR / "overlay.example.yaml")
    # The example's door key is a placeholder; a deployment supplies its own public key.
    document["claims"] = overlay_document()["claims"]
    publisher = FakePublisher(
        message_max_bytes=document["kafka"]["producer_max_request_bytes"]
    )
    with served_key_set() as jwks_url:
        document["sign_in_claims"] = sign_in_claims_document(jwks_url)
        app = create_app(
            overlay=ModelBatchIngestOverlay.model_validate(document),
            publisher=publisher,
        )
        statuses: list[int] = []

        async def keep_status(response: httpx.Response) -> None:
            statuses.append(response.status_code)

        async def resolve() -> str:
            return mint_attach(tenant_id=T1, slug="a")

        resolver: dict[str, Any] = {"resolve_token": resolve}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            event_hooks={"response": [keep_status]},
        ) as client:
            sender = NodeGatewayHttpsIngest(
                config=ModelGatewayHttpsIngestConfig(
                    ingest_url="https://door.example.invalid" + PREFIX,
                    ingest_url_ref="gateway.cloud.https.ingest_url",
                    ingest_auth_ref="gateway.cloud.https.gateway_token",
                    credential_ref="gateway.cloud.https.machine_credential",
                    idempotency_key="event_id",
                    max_batch_records=100,
                    request_timeout_seconds=15.0,
                    retry_initial_seconds=1.0,
                    retry_max_seconds=30.0,
                ),
                tenant_slug="a",
                client=client,
                **resolver,
            )
            # The forwarder sends the tenant-prefixed wire form of each topic.
            await sender.publish_batch(
                [
                    (
                        f"tenant-a.{topic}",
                        T1.encode(),
                        json.dumps({"envelope_id": str(uuid4())}).encode(),
                        {"message-id": str(uuid4()).encode()},
                    )
                    for topic in MACHINE_TOPICS
                ]
            )

    assert statuses == [202]
    assert [call.topic for call in publisher.calls] == [
        f"tenant-a.{topic}" for topic in MACHINE_TOPICS
    ]
    assert {dict(call.headers)["onex-tenant-id"] for call in publisher.calls} == {
        T1.encode()
    }
