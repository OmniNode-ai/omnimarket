# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-consumer-live condition: no live member on the delegate-skill topic pages (OMN-27589)."""

from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.topic_consumer_adapters import (
    InMemoryTopicConsumers,
    KafkaTopicConsumers,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    HandlerDelegationConsumerLive,
    events_for,
    load_settings,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    EnumDelegationConsumerLiveOutcome,
    ModelDelegationConsumerLiveCommand,
    ModelTopicGroupReading,
)

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_TOPIC = "onex.cmd.omnimarket.delegate-skill.v1"
_SERVING = (
    "local.omnimarket.node_delegate_skill_orchestrator.consume.1.3.0"
    f".__i.runtime-main.__t.{_TOPIC}"
)
_OWNER = "omnimarket.node_delegate_skill_orchestrator"
_PROJECTION = (
    "local.omnimarket.projection_live_events.consume.1.3.0"
    f".__i.runtime-main.__t.{_TOPIC}"
)


def _contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((_NODE / "contract.yaml").read_text())
    return loaded


def _group(state: str, on_topic: int, members: int | None = None, name: str = _SERVING):
    return ModelTopicGroupReading(
        group=name,
        state=state,
        members=on_topic if members is None else members,
        topic_members=on_topic,
    )


class _Delivery:
    def __init__(self) -> None:
        self.requests: list[ModelLabAlarmDeliveryRequest] = []

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=(),
            cleared=(),
            retried=(),
            state_kept=True,
        )


def _run(reader: InMemoryTopicConsumers, *, write: bool = True):
    delivery = _Delivery()
    handler = HandlerDelegationConsumerLive(
        settings=load_settings(), reader=reader, delivery=delivery
    )
    result = handler.handle(
        ModelDelegationConsumerLiveCommand(correlation_id="c1", write=write)
    )
    return result, delivery


def test_delegation_consumer_no_member_is_an_alarm() -> None:
    result, delivery = _run(InMemoryTopicConsumers((_group("EMPTY", 0),), listed=1))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.ALARM
    assert _TOPIC in result.alarms[0]
    assert delivery.requests[0].outcome is EnumDeliveryCondition.ALARM
    assert delivery.requests[0].condition == "delegation_consumer_live"


def test_delegation_consumer_a_live_member_is_ok_and_clears_the_episode() -> None:
    result, delivery = _run(InMemoryTopicConsumers((_group("STABLE", 1),), listed=4))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.OK
    assert result.alarms == ()
    assert delivery.requests[0].cleared_subjects == (f"delegation-consumer:{_TOPIC}",)


def test_delegation_consumer_an_unreadable_broker_is_indeterminate() -> None:
    reader = InMemoryTopicConsumers(
        (), listed=0, unreadable="unreadable (KafkaException)"
    )
    result, delivery = _run(reader)
    assert result.outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE
    assert result.alarms == ()
    assert delivery.requests[0].outcome is EnumDeliveryCondition.INDETERMINATE


def test_delegation_consumer_a_listing_with_no_group_at_all_is_indeterminate() -> None:
    """A login with no right to describe groups is shown none, which says nothing about the consumer."""
    result, _ = _run(InMemoryTopicConsumers((), listed=0))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE


def test_delegation_consumer_a_rebalancing_group_of_the_topic_is_indeterminate() -> (
    None
):
    reading = _group("PREPARING_REBALANCING", 0, members=1)
    result, _ = _run(InMemoryTopicConsumers((reading,), listed=1))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE


def test_delegation_consumer_a_probe_delivers_nothing() -> None:
    _, delivery = _run(InMemoryTopicConsumers((), listed=3), write=False)
    assert delivery.requests == []


def test_delegation_consumer_contract_row_pages_through_the_router() -> None:
    contract = _contract()
    (row,) = [
        r
        for r in contract["alarm_sources"]
        if r["condition"] == "delegation_consumer_live"
    ]
    assert (row["severity"], row["posts_via"]) == ("page", "router")
    assert contract["delegation_consumer_live"]["topic"] == _TOPIC
    result, _ = _run(InMemoryTopicConsumers((), listed=1))
    emitted = {t for t, _ in events_for(result, load_topics())}
    assert emitted <= set(contract["externally_consumed_topics"])


class _Admin:
    """The confluent admin surface the reader calls."""

    def __init__(self, groups: dict[str, tuple[str, list[str]]], errors: list[str]):
        self._groups = groups
        self._errors = errors

    def list_consumer_groups(self, **_: object) -> Future[Any]:
        return _done(
            SimpleNamespace(
                errors=self._errors,
                valid=[
                    SimpleNamespace(group_id=g, state=SimpleNamespace(name=s))
                    for g, (s, _) in self._groups.items()
                ],
            )
        )

    def describe_consumer_groups(
        self, group_ids: list[str], **_: object
    ) -> dict[str, Future[Any]]:
        out: dict[str, Future[Any]] = {}
        for gid in group_ids:
            state, topics = self._groups[gid]
            members = [
                SimpleNamespace(
                    assignment=SimpleNamespace(
                        topic_partitions=[SimpleNamespace(topic=t)]
                    )
                )
                for t in topics
            ]
            out[gid] = _done(
                SimpleNamespace(state=SimpleNamespace(name=state), members=members)
            )
        return out


def _done(value: object) -> Future[Any]:
    future: Future[Any] = Future()
    future.set_result(value)
    return future


def _reader(admin: _Admin) -> KafkaTopicConsumers:
    return KafkaTopicConsumers(
        lambda: {}, timeout_seconds=1, admin_factory=lambda _: admin
    )


def test_delegation_consumer_reader_counts_members_assigned_the_topic() -> None:
    reading = _reader(
        _Admin(
            {
                _SERVING: ("STABLE", [_TOPIC]),
                _PROJECTION: ("EMPTY", []),
                "local.x.y.consume.1.__t.onex.cmd.other.v1": ("STABLE", ["x"]),
            },
            [],
        )
    ).read(_TOPIC, _OWNER)
    assert reading.listed == 3
    assert {g.group: g.topic_members for g in reading.groups} == {_SERVING: 1}


def test_delegation_consumer_live_projections_do_not_hide_a_missing_server() -> None:
    """The broker as read on the dev lane: two projections Stable on the topic, the orchestrator's group Empty."""
    result, _ = _run_reader(
        _reader(
            _Admin(
                {_SERVING: ("EMPTY", []), _PROJECTION: ("STABLE", [_TOPIC])},
                [],
            )
        )
    )
    assert result.outcome is EnumDelegationConsumerLiveOutcome.ALARM


def test_delegation_consumer_reader_refuses_a_partial_listing() -> None:
    result, _ = _run_reader(_reader(_Admin({}, ["a broker did not answer"])))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE


def _run_reader(reader: KafkaTopicConsumers):
    handler = HandlerDelegationConsumerLive(
        settings=load_settings(), reader=reader, delivery=None
    )
    return handler.handle(ModelDelegationConsumerLiveCommand(correlation_id="c2")), None


def test_delegation_consumer_the_canary_tick_runs_it_and_an_alarm_wins_the_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm as runtime

    ran: list[str] = []
    overlay = object()
    monkeypatch.setattr(runtime, "load_overlay", lambda: overlay)
    monkeypatch.setattr(runtime, "journal_exit", lambda _v, code, **_: code)
    monkeypatch.setattr(runtime, "run_delegation_chain_canary", lambda *_a, **_k: 0)

    def consumer(verb: str, **_: object) -> int:
        ran.append(verb)
        return 2

    monkeypatch.setattr(runtime, "run_delegation_consumer_live", consumer)
    assert runtime.main(["delegation-chain-canary"]) == 2
    assert runtime.main(["delegation-chain-canary-probe"]) == 2
    assert ran == ["delegation-consumer-live", "delegation-consumer-live-probe"]


def test_delegation_consumer_a_stable_group_of_another_topic_is_still_an_alarm() -> (
    None
):
    result, _ = _run(
        InMemoryTopicConsumers((_group("STABLE", 0, members=2),), listed=1)
    )
    assert result.outcome is EnumDelegationConsumerLiveOutcome.ALARM


def test_delegation_consumer_every_declared_backend_has_its_own_reader() -> None:
    """The overlay's backend picks the reader from a table, not a compare in code."""
    from typing import get_args

    from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions as runtime
    from omnimarket.nodes.node_lab_alarm.overlay import ModelAlarmBackend

    declared = set(get_args(ModelAlarmBackend.model_fields["backend"].annotation))
    assert set(runtime._DELEGATION_CONSUMER_READERS) == declared
