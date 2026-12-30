# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27910: the door carries a runtime's delegation terminals, each only under its own tenant's slug.

A local runtime's delegation-completed and delegation-failed events reach the cloud through this door. The door
declares both topics, writes each on ``tenant-<slug>.<topic>`` for the tenant its token names, and refuses a
record that names another tenant's wire topic, so one tenant cannot place a run on another tenant's topic.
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

COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_gateway_batch_ingest_effect/contract.yaml"
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _overlay_with_delegation() -> ModelBatchIngestOverlay:
    document = copy.deepcopy(overlay_document())
    document["topics"].extend(
        [
            {"topic": COMPLETED, "topic_max_message_bytes": 4096},
            {"topic": FAILED, "topic_max_message_bytes": 4096},
        ]
    )
    return ModelBatchIngestOverlay.model_validate(document)


def test_contract_declares_both_delegation_terminals() -> None:
    contract = _contract()
    assert {COMPLETED, FAILED} <= set(contract["event_bus"]["publish_topics"])
    assert {COMPLETED, FAILED} <= {e["topic"] for e in contract["published_events"]}


def test_contract_grants_the_runtime_write_on_both_delegation_terminals() -> None:
    grants = {
        (g["name"], g["operation"])
        for entry in _contract()["broker_acl_grants"]
        for g in entry["grants"]
    }
    for topic in (COMPLETED, FAILED):
        assert (topic, "WRITE") in grants
        assert (topic, "DESCRIBE") in grants


@pytest.mark.parametrize("topic", [COMPLETED, FAILED])
async def test_a_delegation_terminal_lands_on_its_own_tenant_topic(topic: str) -> None:
    app, publisher = make_app(_overlay_with_delegation())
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


@pytest.mark.parametrize("topic", [COMPLETED, FAILED])
async def test_a_tenant_cannot_publish_a_delegation_terminal_under_another_slug(
    topic: str,
) -> None:
    app, publisher = make_app(_overlay_with_delegation())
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


async def test_two_tenants_terminals_land_on_two_topics() -> None:
    app, publisher = make_app(_overlay_with_delegation())
    first = await post(
        app, batch(record(COMPLETED, b'{"n":1}')), token=mint(tenant_id=T1, slug="a")
    )
    second = await post(
        app, batch(record(COMPLETED, b'{"n":1}')), token=mint(tenant_id=T2, slug="b")
    )
    assert (first.status, second.status) == (202, 202)
    assert [c.topic for c in publisher.calls] == [
        "tenant-a." + COMPLETED,
        "tenant-b." + COMPLETED,
    ]
    assert [dict(c.headers)["onex-tenant-id"] for c in publisher.calls] == [
        T1.encode(),
        T2.encode(),
    ]
