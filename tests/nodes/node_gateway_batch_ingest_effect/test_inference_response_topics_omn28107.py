# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28107: the door carries inference response terminals, each only under its own tenant's slug.

An inference-response and inference-response-failed event reach the cloud through this door. The door declares
both topics, writes each on ``tenant-<slug>.<topic>`` for the tenant its token names, and refuses a record that
names another tenant's wire topic, so one tenant cannot place a response on another tenant's topic.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    T1,
    T2,
    batch,
    make_app,
    mint,
    overlay_document,
    post,
    record,
)

pytestmark = pytest.mark.unit

RESPONSE = "onex.evt.omnibase-infra.inference-response.v1"
RESPONSE_FAILED = "onex.evt.omnibase-infra.inference-response-failed.v1"
CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_gateway_batch_ingest_effect/contract.yaml"
)
OVERLAY_EXAMPLE = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_gateway_batch_ingest_effect/overlay.example.yaml"
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _overlay_example() -> dict[str, Any]:
    loaded = yaml.safe_load(OVERLAY_EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _overlay_with_inference_response() -> ModelBatchIngestOverlay:
    document = copy.deepcopy(overlay_document())
    # The allowlist entries come from the shipped example, so the door admits only what that example lists.
    document["topics"].extend(
        {"topic": entry["topic"], "topic_max_message_bytes": 4096}
        for entry in _overlay_example()["topics"]
        if entry["topic"] in (RESPONSE, RESPONSE_FAILED)
    )
    return ModelBatchIngestOverlay.model_validate(document)


def test_contract_declares_both_inference_response_terminals() -> None:
    contract = _contract()
    assert {RESPONSE, RESPONSE_FAILED} <= set(contract["event_bus"]["publish_topics"])
    assert {RESPONSE, RESPONSE_FAILED} <= {
        e["topic"] for e in contract["published_events"]
    }


def test_contract_grants_the_runtime_write_on_both_inference_response_terminals() -> (
    None
):
    grants = {
        (g["name"], g["operation"])
        for entry in _contract()["broker_acl_grants"]
        for g in entry["grants"]
    }
    for topic in (RESPONSE, RESPONSE_FAILED):
        assert (topic, "WRITE") in grants
        assert (topic, "DESCRIBE") in grants


def test_overlay_example_lists_both_inference_response_terminals() -> None:
    overlay = _overlay_example()
    topics = {entry["topic"] for entry in overlay["topics"]}
    assert RESPONSE in topics
    assert RESPONSE_FAILED in topics


@pytest.mark.parametrize("topic", [RESPONSE, RESPONSE_FAILED])
async def test_an_inference_response_terminal_lands_on_its_own_tenant_topic(
    topic: str,
) -> None:
    app, publisher = make_app(_overlay_with_inference_response())
    result = await post(
        app,
        batch(
            record(topic, b'{"n":1}'),
            record(topic, b'{"n":2}', wire_topic="tenant-a." + topic),
        ),
        token=mint(tenant_id=T1, slug="a"),
    )
    assert result.status == 202
    assert {c.topic for c in publisher.calls} == {"tenant-a." + topic}
    for call in publisher.calls:
        stamps = dict(call.headers)
        assert stamps["onex-tenant-id"] == T1.encode()
        assert stamps["onex-tenant-slug"] == b"a"


@pytest.mark.parametrize("topic", [RESPONSE, RESPONSE_FAILED])
async def test_a_tenant_cannot_publish_an_inference_response_terminal_under_another_slug(
    topic: str,
) -> None:
    app, publisher = make_app(_overlay_with_inference_response())
    result = await post(
        app,
        batch(
            record(topic, b'{"n":1}'),
            record(topic, b'{"n":2}', wire_topic="tenant-b." + topic),
        ),
        token=mint(tenant_id=T1, slug="a"),
    )
    assert (result.status, result.body["error"], result.body["index"]) == (
        422,
        "topic-tenant-mismatch",
        1,
    )
    assert publisher.calls == []


async def test_two_tenants_inference_response_terminals_land_on_two_topics() -> None:
    app, publisher = make_app(_overlay_with_inference_response())
    first = await post(
        app, batch(record(RESPONSE, b'{"n":1}')), token=mint(tenant_id=T1, slug="a")
    )
    second = await post(
        app, batch(record(RESPONSE, b'{"n":1}')), token=mint(tenant_id=T2, slug="b")
    )
    assert (first.status, second.status) == (202, 202)
    assert [c.topic for c in publisher.calls] == [
        "tenant-a." + RESPONSE,
        "tenant-b." + RESPONSE,
    ]
    assert [dict(c.headers)["onex-tenant-id"] for c in publisher.calls] == [
        T1.encode(),
        T2.encode(),
    ]


@pytest.mark.parametrize("topic", [RESPONSE, RESPONSE_FAILED])
async def test_another_tenants_token_cannot_answer_on_this_tenants_topic(
    topic: str,
) -> None:
    app, publisher = make_app(_overlay_with_inference_response())
    result = await post(
        app,
        batch(record(topic, b'{"n":1}', wire_topic="tenant-a." + topic)),
        token=mint(tenant_id=T2, slug="b"),
    )
    assert (result.status, result.body["error"], result.body["index"]) == (
        422,
        "topic-tenant-mismatch",
        0,
    )
    assert publisher.calls == []
