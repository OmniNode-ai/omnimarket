# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing tick served from a bus request by the host that takes its lease (OMN-19998).

Every test runs two or more hosts against one topic log and nothing else: no host has a file, so
whatever one host knows of the last tick it read from the log. Golden: one request, two hosts, one
serves; the next tick, on the other host, decides from the state the first one recorded. Error: a host
that died holding the lease is retaken after its deadline and not before; a holder that overran its
deadline cannot write state over the tick that replaced it; missing, stale and oversized inputs end in
the typed failed event. Control: two hosts that read the same lease table get one lease between them.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.landing_bus_tick import (
    EnumBusTickFailureReason,
    EnumBusTickStateSource,
    EnumBusTickStatus,
    ModelLandingBusTickCompletedEvent,
    ModelLandingBusTickFailedEvent,
    ModelLandingBusTickRequest,
    ModelLandingBusTickResult,
    ModelLandingTickStateRecord,
)
from omnimarket.models.landing_decision import ModelLandingDecision, ModelLandingFacts
from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    HandlerPrLandingBusTick,
    bus_tick_topics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    ModelBusTickOverlay,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    NodePathDecider,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_orchestrator import (
    ModelTickSnapshot,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "pr_landing_tick_replay"
    / "scenario_s22_green_disarmed_hold_release.json"
)
OVERLAY = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_pr_landing_bus_tick_effect"
    / "bus_tick.overlay.example.yaml"
)
SCOPE = "acme/infra"
TOPICS = bus_tick_topics()


class _Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


class _DiedError(BaseException):
    """The host stopped mid-tick: nothing after the lease is written."""


class _Decider:
    """The node path, with a hook that runs before the decision and a record of the facts it was given."""

    def __init__(self, before: Callable[[], None] | None = None) -> None:
        self.before = before
        self.facts: list[ModelLandingFacts] = []

    def decide(
        self, facts: ModelLandingFacts, fair_share: bool
    ) -> ModelLandingDecision:
        self.facts.append(facts)
        if self.before is not None:
            self.before()
        return NodePathDecider().decide(facts, fair_share)


class _RacedLog(InMemoryTopicLog):
    """Runs ``race`` once, just before the first lease record is appended."""

    def __init__(self, clock: Callable[[], datetime], lease_topic: str) -> None:
        super().__init__(clock)
        self._lease_topic = lease_topic
        self.race: Callable[[], None] | None = None

    def append(self, topic: str, key: str, value: bytes) -> None:
        if topic == self._lease_topic and self.race is not None:
            race, self.race = self.race, None
            race()
        super().append(topic, key, value)


def _overlay(**changes: object) -> ModelBusTickOverlay:
    document = yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))
    return ModelBusTickOverlay.model_validate({**document, "scope": SCOPE, **changes})


def _snapshot() -> ModelTickSnapshot:
    return ModelTickSnapshot.model_validate_json(FIXTURE.read_text(encoding="utf-8"))


def _record_facts(log: InMemoryTopicLog, clock: _Clock, tick: int) -> None:
    """The snapshot step's record of the fixture's facts as tick ``tick``, observed 30 s before now."""
    facts = _snapshot().facts.model_copy(
        update={"tick": tick, "observed_at": clock() - timedelta(seconds=30)}
    )
    record = ModelLandingTickRecord(
        correlation_id=uuid4(), tick=tick, facts=facts, provenance="test"
    )
    log.append(TOPICS.facts, str(tick), record.model_dump_json().encode("utf-8"))


def _world() -> tuple[_RacedLog, _Clock]:
    """A log that holds one fresh facts record, and the clock every host reads."""
    facts = _snapshot().facts
    clock = _Clock(facts.observed_at + timedelta(seconds=30))
    log = _RacedLog(clock, TOPICS.lease)
    _record_facts(log, clock, facts.tick)
    return log, clock


def _host(
    name: str,
    log: InMemoryTopicLog,
    clock: _Clock,
    *,
    decider: _Decider | None = None,
    overlay: ModelBusTickOverlay | None = None,
) -> HandlerPrLandingBusTick:
    return HandlerPrLandingBusTick(
        overlay=overlay or _overlay(),
        host=name,
        log=log,
        decider=decider or _Decider(),
        clock=clock,
        hands=None,
    )


def _completed(log: InMemoryTopicLog) -> list[ModelLandingBusTickCompletedEvent]:
    return [
        ModelLandingBusTickCompletedEvent.model_validate_json(record.value)
        for record in log.records(TOPICS.completed)
    ]


def _failed(log: InMemoryTopicLog) -> list[ModelLandingBusTickFailedEvent]:
    return [
        ModelLandingBusTickFailedEvent.model_validate_json(record.value)
        for record in log.records(TOPICS.failed)
    ]


def _states(log: InMemoryTopicLog) -> list[ModelLandingTickStateRecord]:
    return [
        ModelLandingTickStateRecord.model_validate_json(record.value)
        for record in log.records(TOPICS.state)
    ]


def test_one_request_two_hosts_one_serves() -> None:
    log, clock = _world()
    first, second = _host("h051", log, clock), _host("h053", log, clock)
    request = first.request("test")

    served = first.handle(request)
    left = second.handle(request)

    assert served.status is EnumBusTickStatus.COMPLETED
    assert served.epoch == 1
    assert served.sequence == 1
    assert served.actions, "the fixture tick decides at least one action"
    assert left.status is EnumBusTickStatus.LEASE_HELD
    assert left.held_by_run == f"h051:{request.correlation_id}"
    events = _completed(log)
    assert [event.host for event in events] == ["h051"]
    assert events[0].mode == "observe"
    assert events[0].writes_performed == 0
    assert events[0].actions == served.actions
    assert len(_states(log)) == 1


def test_two_hosts_that_read_one_lease_table_get_one_lease() -> None:
    """The second host's whole tick lands between the first host's read of the lease table and its write."""
    log, clock = _world()
    first, second = _host("h051", log, clock), _host("h053", log, clock)
    request = first.request("test")
    results: list[ModelLandingBusTickResult] = []
    log.race = lambda: results.append(second.handle(request))

    results.append(first.handle(request))

    assert sorted(result.status.value for result in results) == [
        "completed",
        "lease_refused",
    ]
    assert [event.host for event in _completed(log)] == ["h053"]
    assert len(_states(log)) == 1


def test_next_tick_on_another_host_decides_from_the_state_on_the_bus() -> None:
    log, clock = _world()
    decider = _Decider()
    first = _host("h051", log, clock)
    second = _host("h053", log, clock, decider=decider)

    one = first.handle(first.request("test"))
    clock.advance(121)  # past the first tick's deadline
    _record_facts(log, clock, _snapshot().facts.tick + 1)
    two = second.handle(second.request("test"))

    assert one.state_source is EnumBusTickStateSource.CARRIED
    assert two.status is EnumBusTickStatus.COMPLETED
    assert two.state_source is EnumBusTickStateSource.PROJECTION
    assert (two.epoch, two.sequence) == (2, 2)
    recorded = _states(log)
    assert [state.host for state in recorded] == ["h051", "h053"]
    # the second host was given the state the first host recorded, and it has no other source for it
    assert decider.facts[0].state == recorded[0].state
    assert recorded[0].state != _snapshot().facts.state
    assert _completed(log)[1].state_sequence_read == 1


def test_a_lease_topic_past_its_retention_never_grants_an_epoch_twice() -> None:
    log, clock = _world()
    first, second = _host("h051", log, clock), _host("h053", log, clock)
    one = first.handle(first.request("test"))
    clock.advance(121)
    _record_facts(log, clock, _snapshot().facts.tick + 1)
    log.expire(TOPICS.lease)

    two = second.handle(second.request("test"))

    assert (one.epoch, two.epoch) == (1, 2)
    assert two.state_source is EnumBusTickStateSource.PROJECTION
    assert [state.epoch for state in _states(log)] == [1, 2]


def test_facts_the_state_is_already_past_are_not_decided_twice() -> None:
    log, clock = _world()
    decider = _Decider()
    first = _host("h051", log, clock)
    second = _host("h053", log, clock, decider=decider)
    first.handle(first.request("test"))
    clock.advance(121)

    again = second.handle(second.request("test"))

    assert again.failure_reason is EnumBusTickFailureReason.FACTS_ALREADY_DECIDED
    assert decider.facts == []
    assert len(_states(log)) == 1


def test_a_tick_whose_host_died_is_retaken_after_its_deadline_and_not_before() -> None:
    log, clock = _world()

    def die() -> None:
        raise _DiedError

    dead = _host("h051", log, clock, decider=_Decider(before=die))
    alive = _host("h053", log, clock)
    request = dead.request("test")
    with pytest.raises(_DiedError):
        dead.handle(request)

    assert [ask.correlation_id for ask in alive.unanswered()] == [
        request.correlation_id
    ]
    clock.advance(60)
    assert alive.handle(request).status is EnumBusTickStatus.LEASE_HELD
    clock.advance(61)
    retaken = alive.handle(request)

    assert retaken.status is EnumBusTickStatus.COMPLETED
    assert retaken.epoch == 2
    assert [event.host for event in _completed(log)] == ["h053"]
    assert alive.unanswered() == ()


def test_a_holder_past_its_deadline_cannot_write_state_over_the_tick_that_replaced_it() -> (
    None
):
    log, clock = _world()
    replacement = _host("h053", log, clock)
    replaced: list[ModelLandingBusTickResult] = []

    def overrun() -> None:
        clock.advance(121)
        replaced.append(replacement.handle(request))

    slow = _host("h051", log, clock, decider=_Decider(before=overrun))
    request = slow.request("test")

    result = slow.handle(request)

    assert replaced[0].status is EnumBusTickStatus.COMPLETED
    assert result.status is EnumBusTickStatus.FAILED
    assert result.failure_reason is EnumBusTickFailureReason.STATE_FENCED
    assert [state.host for state in _states(log)] == ["h053"]
    assert [event.host for event in _completed(log)] == ["h053"]
    assert [event.reason for event in _failed(log)] == [
        EnumBusTickFailureReason.STATE_FENCED
    ]


def test_no_facts_record_fails_typed() -> None:
    clock = _Clock(datetime(2026, 12, 9, tzinfo=UTC))
    log = InMemoryTopicLog(clock)
    host = _host("h053", log, clock)

    result = host.handle(host.request("test"))

    assert result.failure_reason is EnumBusTickFailureReason.FACTS_MISSING
    assert [event.reason for event in _failed(log)] == [
        EnumBusTickFailureReason.FACTS_MISSING
    ]
    assert _states(log) == []


def test_a_stale_facts_record_fails_typed() -> None:
    log, clock = _world()
    clock.advance(901)
    host = _host("h053", log, clock)

    result = host.handle(host.request("test"))

    assert result.failure_reason is EnumBusTickFailureReason.FACTS_STALE
    assert _states(log) == []
    assert _completed(log) == []


def test_a_state_over_the_bound_is_never_offered_to_the_broker() -> None:
    log, clock = _world()
    host = _host("h053", log, clock, overlay=_overlay(state_max_bytes=10))

    result = host.handle(host.request("test"))

    assert result.failure_reason is EnumBusTickFailureReason.STATE_TOO_LARGE
    assert _states(log) == []


def test_a_request_of_another_scope_is_not_this_hosts() -> None:
    log, clock = _world()
    host = _host("h053", log, clock)
    other = ModelLandingBusTickRequest(
        correlation_id=uuid4(),
        scope="acme/other",
        requested_at=clock(),
        requested_by="test",
    )
    log.append(TOPICS.request, other.scope, other.model_dump_json().encode("utf-8"))

    assert host.unanswered() == ()
    with pytest.raises(ValueError, match="scope"):
        host.handle(other)


def test_a_request_older_than_the_bound_is_not_served() -> None:
    log, clock = _world()
    host = _host("h053", log, clock)
    host.request("test")
    clock.advance(601)

    assert host.unanswered() == ()


def test_the_tick_topics_are_the_ones_the_contract_declares() -> None:
    assert TOPICS.request == "onex.cmd.omnimarket.pr-landing-bus-tick-requested.v1"
    assert TOPICS.completed == "onex.evt.omnimarket.pr-landing-bus-tick-completed.v1"
    assert TOPICS.failed == "onex.evt.omnimarket.pr-landing-bus-tick-failed.v1"
    assert TOPICS.state == "onex.evt.omnimarket.pr-landing-bus-tick-state-recorded.v1"
    assert TOPICS.lease == "onex.evt.omnimarket.pr-landing-bus-tick-lease-recorded.v1"
    assert TOPICS.facts == "onex.evt.omnimarket.pr-landing-tick-facts-recorded.v1"
