# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-consumer-live condition: no live member on the delegate-skill topic pages (OMN-27589)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.delegation_consumer_adapters import (
    KafkaDelegationConsumerGroups,
    load_settings,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    CONDITION,
    HandlerDelegationConsumerLive,
    events_for,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_chain_canary import (
    EnumDelegationChainCanaryFault,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    EnumDelegationConsumerLiveFault,
    EnumDelegationConsumerLiveOutcome,
    ModelDelegationConsumerGroup,
    ModelDelegationConsumerLiveCommand,
    ModelDelegationConsumerLiveResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationGroupsUnreadableError,
    ProtocolAlarmDelivery,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm import run_delegation_tick
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_TOPIC = "onex.cmd.omnimarket.delegate-skill.v1"
_OWNED = (
    "local.omnimarket.node_delegate_skill_orchestrator.consume.1.3.0"
    f".__i.runtime-delegation.__t.{_TOPIC}"
)
_PROJECTION = f"local.omnimarket.projection_live_events.consume.1.3.0.__t.{_TOPIC}"


class _Groups:
    def __init__(self, *groups: ModelDelegationConsumerGroup, error: str = "") -> None:
        self.groups = groups
        self.error = error

    def read(self) -> tuple[ModelDelegationConsumerGroup, ...]:
        if self.error:
            raise DelegationGroupsUnreadableError(self.error)
        return self.groups


class _Delivery:
    def __init__(self) -> None:
        self.requests: list[object] = []
        self.failing = False

    def handle(self, request: object) -> None:
        self.requests.append(request)
        raise OSError("channel down")


def _group(
    group: str = _OWNED, state: str = "STABLE", members: int = 1
) -> ModelDelegationConsumerGroup:
    return ModelDelegationConsumerGroup(group=group, state=state, members=members)


def _run(
    source: _Groups,
    *,
    delivery: ProtocolAlarmDelivery | None = None,
    write: bool = True,
    fault: EnumDelegationConsumerLiveFault | None = None,
) -> ModelDelegationConsumerLiveResult:
    return HandlerDelegationConsumerLive(
        settings=load_settings(), source=source, delivery=delivery
    ).handle(
        ModelDelegationConsumerLiveCommand(
            correlation_id="c-1",
            write=write,
            fault=fault or EnumDelegationConsumerLiveFault.NONE,
        )
    )


@pytest.mark.parametrize(
    "groups",
    [
        (),
        (_group(state="EMPTY", members=0),),
        (_group(state="DEAD", members=0),),
    ],
    ids=["no-group", "empty", "dead"],
)
def test_delegation_consumer_no_member_alarms(
    groups: tuple[ModelDelegationConsumerGroup, ...],
) -> None:
    result = _run(_Groups(*groups))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith(f"delegation-consumer:{_TOPIC}: ")


@pytest.mark.parametrize(
    "state", ["STABLE", "PREPARING_REBALANCE", "COMPLETING_REBALANCE"]
)
def test_delegation_consumer_live_member_is_ok(state: str) -> None:
    result = _run(_Groups(_group(state=state)))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.OK
    assert result.alarms == ()
    assert result.failure == ""


def test_delegation_consumer_unreadable_broker_is_indeterminate() -> None:
    result = _run(_Groups(error="unreadable (KafkaException)"))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE
    assert result.alarms == ()
    topics = load_topics()
    assert [t for t, _ in events_for(result, topics)] == [
        topics["delegation_consumer_live_run_started"],
        topics["delegation_consumer_live_run_failed"],
    ]


def test_delegation_consumer_delivers_once_and_clears_on_ok() -> None:
    from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
        InMemoryAlarmChannel,
        InMemoryAlarmLedger,
        InMemoryDeliveryState,
    )

    channel = InMemoryAlarmChannel()
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load(
            (_NODES / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
                encoding="utf-8"
            )
        )
    )
    delivery = HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=channel,
        ledger=InMemoryAlarmLedger(),
        state=InMemoryDeliveryState(),
        clock=lambda: datetime(2026, 12, 25, 12, 0, tzinfo=UTC),
    )
    first = _run(_Groups(), delivery=delivery)
    assert "channel=delivered" in first.delivery[0]
    assert first.delivery[0].startswith(f"{CONDITION}:")
    assert "channel=suppressed" in _run(_Groups(), delivery=delivery).delivery[0]
    _run(_Groups(_group()), delivery=delivery)
    assert "channel=delivered" in _run(_Groups(), delivery=delivery).delivery[0]


def test_delegation_consumer_failed_delivery_is_named() -> None:
    result = _run(_Groups(), delivery=_Delivery())
    assert "delivery-unavailable:OSError" in result.failure


def test_delegation_consumer_drill_and_probe_deliver_nothing() -> None:
    delivery = _Delivery()
    drill = _run(
        _Groups(_group()),
        delivery=delivery,
        fault=EnumDelegationConsumerLiveFault.CONSUMER_ABSENT,
    )
    assert drill.outcome is EnumDelegationConsumerLiveOutcome.ALARM
    _run(_Groups(), delivery=delivery, write=False)
    assert delivery.requests == []


class _Named:
    def __init__(self, name: str) -> None:
        self.name = name


class _Listed:
    def __init__(self, group_id: str, state: str) -> None:
        self.group_id = group_id
        self.state = _Named(state)


class _Future:
    def __init__(self, value: object) -> None:
        self.value = value

    def result(self, timeout: float) -> object:
        return self.value


class _Listing:
    def __init__(self, valid: list[_Listed], errors: list[object]) -> None:
        self.valid = valid
        self.errors = errors


class _Description:
    def __init__(self, members: int) -> None:
        self.members = [object()] * members
        self.state = _Named("STABLE")


class _Admin:
    def __init__(
        self, listed: list[_Listed], errors: list[object] | None = None
    ) -> None:
        self.listing = _Listing(listed, errors or [])
        self.described: list[str] = []

    def list_consumer_groups(self, request_timeout: float) -> _Future:
        return _Future(self.listing)

    def describe_consumer_groups(
        self, group_ids: list[str], request_timeout: float
    ) -> dict[str, _Future]:
        self.described.extend(group_ids)
        return {g: _Future(_Description(2)) for g in group_ids}


def _adapter(admin: _Admin) -> KafkaDelegationConsumerGroups:
    return KafkaDelegationConsumerGroups(
        load_settings(), client_config=lambda: {}, admin_factory=lambda _: admin
    )


def test_delegation_consumer_another_reader_of_the_topic_does_not_count() -> None:
    """A live projection on the topic cannot serve a delegation."""
    result = HandlerDelegationConsumerLive(
        settings=load_settings(),
        source=_adapter(_Admin([_Listed(_PROJECTION, "STABLE")])),
        delivery=None,
    ).handle(ModelDelegationConsumerLiveCommand(correlation_id="c-2"))
    assert result.outcome is EnumDelegationConsumerLiveOutcome.ALARM


def test_delegation_consumer_adapter_describes_only_the_owning_nodes_groups() -> None:
    admin = _Admin(
        [
            _Listed(_OWNED, "STABLE"),
            _Listed(_PROJECTION, "STABLE"),
            _Listed("x", "EMPTY"),
        ]
    )
    assert _adapter(admin).read() == (_group(members=2),)
    assert admin.described == [_OWNED]


@pytest.mark.parametrize(
    "admin",
    [
        # A login that may list nothing sees an empty broker; that is not a reading.
        _Admin([]),
        _Admin([_Listed(_OWNED, "STABLE")], errors=[RuntimeError("denied")]),
    ],
    ids=["nothing-visible", "partial-listing"],
)
def test_delegation_consumer_adapter_refuses_an_unreadable_broker(
    admin: _Admin,
) -> None:
    with pytest.raises(DelegationGroupsUnreadableError):
        _adapter(admin).read()


def test_delegation_consumer_contract_names_the_orchestrator_topic_and_pages() -> None:
    settings = load_settings()
    owner = yaml.safe_load(
        (_NODES / "node_delegate_skill_orchestrator/contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert settings.topic == _TOPIC
    assert settings.topic in owner["event_bus"]["subscribe_topics"]
    assert settings.consumer_node == owner["name"]
    contract = yaml.safe_load(
        (_NODES / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    [row] = [r for r in contract["alarm_sources"] if r["condition"] == CONDITION]
    assert (row["severity"], row["posts_via"], row["operation"]) == (
        "page",
        "router",
        CONDITION,
    )


def test_delegation_consumer_runs_on_the_chain_canary_tick() -> None:
    """The existing CronJob's verb reads the consumer too, so it needs no manifest change."""
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_NODES / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    ).model_copy(update={"alarm_delivery": None, "verdict_record": None})
    lines: list[str] = []
    consumer = HandlerDelegationConsumerLive(
        settings=load_settings(), source=_Groups(), delivery=None
    )
    code = run_delegation_tick(
        "delegation-chain-canary",
        EnumDelegationChainCanaryFault.NONE,
        overlay=overlay,
        consumer=consumer,
        out=lines.append,
    )
    assert code == 2
    text = "".join(lines)
    assert "DELEGATION-CONSUMER-LIVE outcome=ALARM" in text
    assert "DELEGATION-CHAIN-CANARY outcome=" in text
