# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-17427 -- the hook-ledger writer covers every tenant, not one canary.

THE DEFECT. ``config.hook_ledger.cloud_wire_scope.tenant_slugs`` listed one
tenant, so the writer subscribed to that tenant's four hook topics and to
nothing else. Every other team's topics (``tenant-cloud-owner.onex.evt.
omniclaude.tool-executed.v1`` carried 614 events of one session) were never
read, so those sessions never reached ``public.hook_events``.

THE FIX under test: a pattern subscription over ``tenant-<slug>.<hook topic>``.
Each assertion below is on the topic names the broker would deliver, not on an
intermediate, so a pattern that is too narrow (the old defect) or too wide (it
would admit a topic that is not a hook class) fails on the string itself.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_projection_hook_ledger.handlers.handler_hook_ledger_projection import (
    HandlerHookLedgerProjection,
)
from omnimarket.projection.runner import BaseProjectionRunner

CONTRACT_PATH = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_hook_ledger"
    / "contract.yaml"
)

CLASSES = (
    "session-started",
    "prompt-submitted",
    "tool-executed",
    "session-ended",
)

CANARY_SLUG = "beta-gateway-canary-79afa7263852"


def _runner() -> HandlerHookLedgerProjection:
    runner = HandlerHookLedgerProjection.__new__(HandlerHookLedgerProjection)
    runner._load_contract()  # type: ignore[attr-defined]
    return runner


def _wire(slug: str, cls: str) -> str:
    return f"tenant-{slug}.onex.evt.omniclaude.{cls}.v1"


@pytest.mark.unit
def test_contract_declares_every_tenant_and_no_slug_list() -> None:
    with open(CONTRACT_PATH) as fh:
        scope = yaml.safe_load(fh)["config"]["hook_ledger"]["cloud_wire_scope"]
    assert scope == {"all_tenants": True}


@pytest.mark.unit
@pytest.mark.parametrize("scope", [{}, {"all_tenants": False}, {"tenant_slugs": ["x"]}])
def test_a_scope_that_is_not_all_tenants_is_refused(
    tmp_path: Path, scope: dict[str, Any]
) -> None:
    """Fail-closed: a retired or empty scope must not become a silent-zero writer."""
    contract = yaml.safe_load(CONTRACT_PATH.read_text())
    contract["config"]["hook_ledger"]["cloud_wire_scope"] = scope
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract))
    runner = HandlerHookLedgerProjection.__new__(HandlerHookLedgerProjection)
    with pytest.raises(ValueError, match="all_tenants"):
        runner._load_contract(path)  # type: ignore[attr-defined]


@pytest.mark.unit
@pytest.mark.parametrize("slug", ["cloud-owner", CANARY_SLUG, "some-new-team"])
@pytest.mark.parametrize("cls", CLASSES)
def test_every_tenants_hook_topics_match_the_subscription_pattern(
    slug: str, cls: str
) -> None:
    runner = _runner()
    topic = _wire(slug, cls)
    assert re.fullmatch(runner.topic_pattern, topic), topic
    assert runner.in_wire_scope(topic)


@pytest.mark.unit
@pytest.mark.parametrize(
    "topic",
    [
        "onex.evt.omniclaude.tool-executed.v1",  # bare canonical, no tenant
        "tenant-cloud-owner.onex.evt.omniclaude.tool-called.v1",  # not a hook class
        "tenant-cloud-owner.onex.evt.omniclaude.tool-executed.v2",
        "tenant-cloud-owner.onex.evt.other.tool-executed.v1",
        "tenant-a.b.onex.evt.omniclaude.tool-executed.v1",  # dotted slug
        "tenant-.onex.evt.omniclaude.tool-executed.v1",  # empty slug
        "xtenant-cloud-owner.onex.evt.omniclaude.tool-executed.v1",
        "tenant-cloud-owner.onex.evt.omniclaude.tool-executed.v1.extra",
    ],
)
def test_the_pattern_admits_nothing_that_is_not_a_tenant_hook_class(
    topic: str,
) -> None:
    runner = _runner()
    assert not re.fullmatch(runner.topic_pattern, topic), topic
    assert not runner.in_wire_scope(topic)


@pytest.mark.unit
def test_a_reserved_tenant_prefix_is_out_of_scope_not_an_error() -> None:
    """The pattern may hand over a topic the single resolver refuses."""
    assert _runner().in_wire_scope(_wire("system", "tool-executed")) is False


@pytest.mark.unit
def test_topics_stay_the_canonical_classes() -> None:
    assert _runner().topics == [f"onex.evt.omniclaude.{cls}.v1" for cls in CLASSES]


@pytest.mark.unit
def test_an_empty_class_list_is_refused_rather_than_matching_nothing() -> None:
    with pytest.raises(ValueError, match="subscribe_topics"):
        HandlerHookLedgerProjection.build_wire_topic_pattern([])


@pytest.mark.unit
def test_base_runner_default_is_the_explicit_topic_list() -> None:
    assert BaseProjectionRunner.topic_pattern.fget(object()) is None  # type: ignore[attr-defined]


@pytest.mark.unit
def test_consumer_subscribes_by_pattern_and_passes_no_topic_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bus-client seam: aiokafka's own ``subscribe(pattern=...)`` is used."""
    from omnimarket.projection import runner as runner_mod

    built: dict[str, Any] = {}

    class _FakeConsumer:
        def __init__(self, *topics: str, **kwargs: Any) -> None:
            built["topics"] = topics
            built["subscribed"] = None

        def subscribe(self, **kwargs: Any) -> None:
            built["subscribed"] = kwargs

    monkeypatch.setattr(runner_mod, "AIOKafkaConsumer", _FakeConsumer)
    monkeypatch.delenv("KAFKA_TOPIC_NAMESPACE", raising=False)
    runner = _runner()
    runner._group_id = "g"  # type: ignore[attr-defined]
    runner._client_id = "c"  # type: ignore[attr-defined]
    runner._new_consumer("broker:9092")  # type: ignore[attr-defined]
    assert built["topics"] == ()
    assert built["subscribed"] == {"pattern": runner.topic_pattern}
