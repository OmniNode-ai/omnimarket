# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27910: the cloud fold keeps each tenant's delegation runs under the tenant the door verified."""

from __future__ import annotations

import json
import re
import uuid
from importlib import resources
from typing import Any

import pytest

from omnimarket.nodes.node_delegation_tenant_fold_effect.handlers.handler_delegation_tenant_fold import (
    FOLDED_FROM,
    HandlerDelegationTenantFold,
    wire_topic_pattern,
)
from omnimarket.nodes.node_delegation_tenant_fold_effect.models.model_delegation_tenant_fold import (
    ModelTenantFoldRequest,
    ModelTenantWireRecord,
)
from omnimarket.nodes.node_delegation_tenant_fold_effect.runtime_delegation_tenant_fold import (
    fold_one,
    load_fold_config,
)

pytestmark = pytest.mark.unit

COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
HOUSE = "820272f9-4aaf-5add-a2df-0af942852ab2"
CUSTOMER = "bcbc964b-f764-4c3d-8eab-b2ad9ddf0db9"
TOPICS = frozenset({COMPLETED, FAILED})


def _value(
    envelope_tenant: str | None = None,
    payload_tenant: str | None = None,
    correlation_id: str | None = None,
) -> bytes:
    payload: dict[str, Any] = {
        "correlation_id": correlation_id or str(uuid.uuid4()),
        "model_name": "Muse-Glimmer-1.5-30B",
    }
    if payload_tenant is not None:
        payload["tenant_id"] = payload_tenant
    document: dict[str, Any] = {"envelope_id": str(uuid.uuid4()), "payload": payload}
    if envelope_tenant is not None:
        document["tenant_id"] = envelope_tenant
    return json.dumps(document).encode()


def _record(
    slug: str,
    tenant_id: str,
    value: bytes,
    *,
    topic: str = COMPLETED,
    stamp_slug: str | None = None,
    stamps: bool = True,
) -> ModelTenantWireRecord:
    headers: tuple[tuple[str, bytes], ...] = ()
    if stamps:
        headers = (
            ("message-id", b"m-1"),
            ("onex-tenant-id", tenant_id.encode()),
            ("onex-tenant-slug", (stamp_slug or slug).encode()),
        )
    return ModelTenantWireRecord(
        wire_topic=f"tenant-{slug}.{topic}", key=b"k", value=value, headers=headers
    )


def _fold(record: ModelTenantWireRecord) -> Any:
    return HandlerDelegationTenantFold().handle(
        ModelTenantFoldRequest(record=record, canonical_topics=TOPICS)
    )


@pytest.mark.parametrize("topic", [COMPLETED, FAILED])
def test_a_terminal_folds_onto_its_canonical_topic_under_the_stamped_tenant(
    topic: str,
) -> None:
    outcome = _fold(_record("omninode", HOUSE, _value(HOUSE, HOUSE), topic=topic))
    assert (outcome.decision, outcome.topic, outcome.tenant_id) == (
        "folded",
        topic,
        HOUSE,
    )
    folded = json.loads(outcome.value)
    assert folded["tenant_id"] == HOUSE
    assert folded["payload"]["tenant_id"] == HOUSE
    assert folded["payload"]["model_name"] == "Muse-Glimmer-1.5-30B"
    assert dict(outcome.headers)[FOLDED_FROM] == f"tenant-omninode.{topic}".encode()
    assert dict(outcome.headers)["onex-tenant-id"] == HOUSE.encode()


def test_an_unstamped_terminal_takes_the_door_verified_tenant() -> None:
    outcome = _fold(_record("operator-mac", CUSTOMER, _value()))
    folded = json.loads(outcome.value)
    assert (folded["tenant_id"], folded["payload"]["tenant_id"]) == (CUSTOMER, CUSTOMER)


def test_two_tenants_runs_stay_separate_even_with_one_correlation_id() -> None:
    shared = str(uuid.uuid4())
    first = _fold(_record("omninode", HOUSE, _value(correlation_id=shared)))
    second = _fold(_record("operator-mac", CUSTOMER, _value(correlation_id=shared)))
    assert [o.decision for o in (first, second)] == ["folded", "folded"]
    assert [json.loads(o.value)["payload"]["tenant_id"] for o in (first, second)] == [
        HOUSE,
        CUSTOMER,
    ]


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (_record("omninode", HOUSE, _value(CUSTOMER)), "tenant-claim-mismatch"),
        (_record("omninode", HOUSE, _value(None, CUSTOMER)), "tenant-claim-mismatch"),
        (
            _record("omninode", HOUSE, _value(HOUSE, "omninode")),
            "tenant-claim-mismatch",
        ),
        (_record("omninode", HOUSE, _value(), stamps=False), "door-stamp-missing"),
        (
            _record("omninode", HOUSE, _value(), stamp_slug="operator-mac"),
            "door-stamp-slug-mismatch",
        ),
        (_record("omninode", "not-a-uuid", _value()), "door-stamp-tenant-invalid"),
        (_record("omninode", HOUSE, b"not json"), "value-not-json"),
        (_record("omninode", HOUSE, b"[1]"), "value-not-object"),
        (
            _record(
                "omninode",
                HOUSE,
                _value(),
                topic="onex.evt.omniclaude.tool-executed.v1",
            ),
            "topic-not-declared",
        ),
    ],
)
def test_a_record_that_cannot_prove_one_tenant_is_refused_by_name(
    record: ModelTenantWireRecord, reason: str
) -> None:
    outcome = _fold(record)
    assert (outcome.decision, outcome.reason) == ("refused", reason)
    assert outcome.value is None


def test_a_bare_topic_is_refused() -> None:
    record = ModelTenantWireRecord(wire_topic=COMPLETED, value=_value(HOUSE))
    assert _fold(record).reason == "wire-topic-has-no-tenant"


def test_the_pattern_matches_every_tenant_and_only_the_declared_terminals() -> None:
    pattern = re.compile(wire_topic_pattern(TOPICS))
    assert pattern.match(f"tenant-omninode.{COMPLETED}")
    assert pattern.match(f"tenant-customer-pass-20261213.{FAILED}")
    assert not pattern.match(COMPLETED)
    assert not pattern.match("tenant-omninode.onex.evt.omniclaude.tool-executed.v1")
    assert not pattern.match(f"tenant-omninode.{COMPLETED}.x")


def test_the_contract_names_the_topics_and_the_refused_topic() -> None:
    config = load_fold_config()
    assert config.canonical_topics == TOPICS
    assert (
        config.refused_topic == "onex.evt.omnimarket.delegation-tenant-fold-refused.v1"
    )
    assert config.consumer_group


def test_every_onex_string_in_the_contract_is_a_topic_the_architectural_lint_accepts() -> (
    None
):
    """The arch lint reads any `onex.` text in a contract as a topic; a group id must not carry it."""
    text = (
        resources.files("omnimarket.nodes.node_delegation_tenant_fold_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    topic = re.compile(
        r"onex\.(cmd|evt|dlq|intent|snapshot)\.[a-z0-9_-]+\.[a-z0-9_-]+\.v[0-9]+"
    )
    offenders = [
        line
        for line in text.splitlines()
        if "onex." in line and "#" not in line and not topic.search(line)
    ]
    assert offenders == []


async def test_fold_one_publishes_the_folded_record_or_the_named_refusal() -> None:
    published: list[tuple[str, bytes | None, bytes]] = []

    async def publish(
        topic: str,
        key: bytes | None,
        value: bytes,
        headers: tuple[tuple[str, bytes], ...],
    ) -> None:
        published.append((topic, key, value))

    handler = HandlerDelegationTenantFold()
    refused_topic = "onex.evt.omnimarket.delegation-tenant-fold-refused.v1"
    await fold_one(
        _record("omninode", HOUSE, _value(HOUSE)),
        handler,
        publish,
        TOPICS,
        refused_topic,
        partition=0,
        offset=7,
    )
    await fold_one(
        _record("omninode", HOUSE, _value(CUSTOMER)),
        handler,
        publish,
        TOPICS,
        refused_topic,
        partition=0,
        offset=8,
    )
    assert [topic for topic, _, _ in published] == [COMPLETED, refused_topic]
    refusal = json.loads(published[1][2])
    assert refusal == {
        "offset": 8,
        "partition": 0,
        "reason": "tenant-claim-mismatch",
        "tenant_slug": "omninode",
        "wire_topic": f"tenant-omninode.{COMPLETED}",
    }
