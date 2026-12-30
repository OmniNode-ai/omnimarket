# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal is asked again as the last read before a merge, arm or enqueue (OMN-20866).

The real orchestrator makes each command and its row; the real effect reads that
row through its real reader and writes to a recording transport. The stored
switch of the goal binding is on. Every repository, number and head is a fixture.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

import pytest
from pydantic import SecretStr

from omnimarket.enums.enum_pr_landing_goal_verdict import EnumPrLandingGoalVerdict
from omnimarket.github_landing.github_landing_transport import (
    UrllibGithubLandingTransport,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
    pending_command,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import EnumPrLandingState
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingGoalJudgedIngress,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import (
    mutation_gate,
    write_authorization,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    HandlerPrLandingGoalBinding,
    judgment_identity,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers import HandlerPrLandingReducer
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    ModelFixtureScenario,
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_github_effect.test_clean_pr_merges_omn_20866 import (
    _command,
)
from tests.unit.nodes.node_pr_landing_orchestrator import (
    test_pr_landing_gate_facts_omn_20866 as gate,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    T0,
    ArmingGate,
    FixedGateFacts,
    admit_goal,
    answer,
    landing_reader,
    only_request,
    requests_in,
)

pytestmark = pytest.mark.unit

# The three writes of a product pull request: the recorded scenario and the merge
# state both reads report (a clean one is merged at once, an unreported one armed).
_WRITES = {
    "merge": ("arm_auto_merge_clean_merges", "clean"),
    "arm": ("arm_auto_merge_200", None),
    "enqueue": ("enqueue_200", "clean"),
}
WRITES = tuple(_WRITES)


class _Settings:
    write_goal_binding = True

    async def read_current(self, overlay_id: str) -> Mapping[str, object]:
        return {"document": {"write_goal_binding": self.write_goal_binding}}


def _max_age() -> int:
    bound = load_contract_config().goal_fact_max_age
    assert bound is not None
    return int(bound.total_seconds())


def _scenario(write: str) -> ModelFixtureScenario:
    name, state = _WRITES[write]
    data = load_scenario(name).model_dump(mode="json")
    body = data["exchanges"][0]["response"]["body"]
    pr = body["data"]["repository"]["pullRequest"]
    if state is None:
        pr.pop("mergeStateStatus", None)
    else:
        pr["mergeStateStatus"] = state.upper()
    pr["baseRefOid"] = "a" * 40
    return ModelFixtureScenario.model_validate(data)


@dataclass
class _Queued:
    """One command the real workflow queued, and the store holding its row."""

    write: str
    handler: HandlerPrLandingOrchestrator
    store: InMemoryPrLandingRowStore
    command: ModelPrLandingGithubRequest

    @property
    def key(self) -> str:
        return f"{self.command.repository}#{self.command.pr_number}"

    async def judge(self, **change: Any) -> None:
        """A further judgment folded by the real workflow."""
        fields: dict[str, Any] = {
            "correlation_id": "00000000-0000-4000-8000-000000000077",
            "repository": self.command.repository,
            "pr_number": self.command.pr_number,
            "head_sha": self.command.head_sha,
            "verdict": "admitted",
            "observed_at": T0 + timedelta(seconds=5),
            **change,
        }
        await self.handler.handle(ModelPrLandingGoalJudgedIngress(**fields))

    async def send(
        self,
        *,
        command: ModelPrLandingGithubRequest | None = None,
        after_seconds: float = 60,
        during_gate: Callable[[], Awaitable[None]] | None = None,
        between: Callable[[], Awaitable[None]] | None = None,
        transport: Any = None,
        **effect: Any,
    ) -> tuple[Any, list[Any]]:
        """Deliver the command to the effect; the writes are what follows the read."""
        fake = transport or FakeGithubLandingTransport(_scenario(self.write))
        stored = landing_reader(self.store)
        reads = 0

        async def load(key: str) -> tuple[str, int] | None:
            nonlocal reads
            reads += 1
            if reads == 2 and between is not None:
                await between()
            return await stored(key)

        write = self.write
        real_gate = pending_command.bind_arm_gate

        class _Gate:
            async def handle(self, request: Any) -> Any:
                if during_gate is not None:
                    await during_gate()
                return await _gate_for(write, real_gate()).handle(request)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(pending_command, "bind_arm_gate", _Gate)
            effect.setdefault(
                "command_pending",
                partial(pending_command.is_command_pending, load=load),
            )
            effect.setdefault(
                "clock", lambda: (T0 + timedelta(seconds=after_seconds)).timestamp()
            )
            effect.setdefault(
                "gate_facts_factory",
                lambda _: FixedGateFacts(pass_every_head=True),
            )
            result = await HandlerPrLandingGithubEffect(
                fake,
                **effect,
            ).handle(command or self.command)
        return result, list(getattr(fake, "sent", ()))[1:]

    async def row(self) -> Any:
        row, _ = await self.store.load(self.key)
        assert row is not None
        return row

    async def move(self, **update: Any) -> None:
        """A further write of the row, as any competing step makes one."""
        row, version = await self.store.load(self.key)
        assert row is not None
        moved = row.model_copy(update=update)
        assert await self.store.compare_and_set(self.key, version, moved)

    async def edit_goal(self, **change: Any) -> None:
        row = await self.row()
        await self.move(goal=row.goal.model_copy(update=change))

    async def settle(self, result: Any) -> list[Any]:
        """The workflow folds the effect's refusal."""
        failed = ModelPrLandingGithubFailedIngress.model_validate_json(
            result.model_dump_json()
        )
        return await self.handler.handle(failed)

    async def ask_again(self, minutes: int) -> None:
        """The next ordinary asking: a watcher observation, its reads, a new command."""
        pr, head = self.command.pr_number, self.command.head_sha
        at = T0 + timedelta(minutes=minutes)
        prompt = gate._observed(pr, head).model_copy(update={"observed_at": at})
        read = only_request(await self.handler.handle(prompt))
        await self.judge(observed_at=at)
        checks = only_request(
            await self.handler.handle(answer(read, pr_state=_state(self.write)))
        )
        emitted = await self.handler.handle(
            gate._head_checks_answer(checks, gate._recorded(3639))
        )
        self.command = only_request(emitted)


def _state(write: str) -> Any:
    name, state = _WRITES[write]
    target = _command(name)
    policy = _scenario(write).exchanges[0].response.body
    assert policy is not None
    pr_state = gate._pr_state(target.pr_number, target.required_head_sha())
    return pr_state.model_copy(
        update={
            "pr_node_id": target.pr_node_id,
            "base_sha": "a" * 40,
            "mergeable_state": state,
            "title": policy["data"]["repository"]["pullRequest"]["title"],
        }
    )


def _gate_for(write: str, real: Any) -> Any:
    """The shipped gate arms only a clean PR, which the effect merges at once.

    So the auto-merge mutation is reached only with a permissive stand-in gate.
    """
    return ArmingGate() if write == "arm" else real


async def _queued(write: str, settings: _Settings | None = None) -> _Queued:
    """Drive the real workflow to the queued command of one write."""
    name, _ = _WRITES[write]
    target = _command(name)
    pr, head = target.pr_number, target.required_head_sha()
    store = InMemoryPrLandingRowStore()
    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=_gate_for(write, HandlerPrArmGate()),
        gate_facts=FixedGateFacts(pass_every_head=True),
        store=store,
        config=replace(
            load_contract_config(),
            queue_repos=frozenset({target.repository} if write == "enqueue" else ()),
        ),
        goal_binding_switch=HandlerPrLandingGoalBinding(
            store=settings or _Settings(), environ={}
        ),
    )
    read = only_request(await handler.handle(gate._observed(pr, head)))
    await admit_goal(handler, target.repository, pr, head)
    pr_state = _state(write)
    checks = only_request(await handler.handle(answer(read, pr_state=pr_state)))
    emitted = await handler.handle(
        gate._head_checks_answer(checks, gate._recorded(3639))
    )
    command = only_request(emitted)
    assert command.operation is target.operation
    assert command.goal_binding is not None
    return _Queued(write, handler, store, command)


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_a_healthy_command_sends_exactly_once(write: str) -> None:
    queued = await _queued(write)
    _, writes = await queued.send()
    assert len(writes) == 1


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_withdrawn_during_the_arm_gate_sends_nothing(
    write: str,
) -> None:
    queued = await _queued(write)
    withdraw = partial(queued.judge, verdict="held", reason="withdrawn")
    _, writes = await queued.send(during_gate=withdraw)
    assert writes == []


_DENIED = "mutation_not_authorized"
_UNKNOWN = "goal_unknown"


async def _assert_refused_up_to_the_record(
    queued: _Queued, result: Any, writes: list[Any], reason: str
) -> None:
    """Nothing written, the reason by name, and the same name on the transition."""
    assert writes == []
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == reason
    emitted = await queued.settle(result)
    (moved,) = gate._transitions(emitted)
    assert moved.withheld_reason == reason
    assert moved.to_state is EnumPrLandingState.CHECKS_PENDING
    assert requests_in(emitted) == [], "asked again by the next asking, not at once"
    assert (await queued.row()).effect_in_flight is None


_FUTURE = T0 + timedelta(hours=1)
_CHANGES: dict[str, tuple[dict[str, Any] | None, str]] = {
    "held": ({"verdict": EnumPrLandingGoalVerdict.HELD}, "goal_held"),
    "other_head": ({"head_sha": "2" * 40}, f"{_UNKNOWN}: other_head"),
    "other_repository": (
        {"repository": "example-org/example-repo"},
        f"{_UNKNOWN}: other_subject",
    ),
    "other_number": ({"pr_number": 1}, f"{_UNKNOWN}: other_subject"),
    "from_future": ({"observed_at": _FUTURE}, f"{_UNKNOWN}: from_future"),
    "too_old": (
        {"observed_at": T0 - timedelta(hours=1)},
        f"{_UNKNOWN}: too_old",
    ),
    "missing": (None, f"{_UNKNOWN}: judgment_missing"),
    "replaced": ({"correlation_id": uuid4()}, "goal_replaced"),
}


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("when", ["while_queued", "during_gate"])
@pytest.mark.parametrize("change", list(_CHANGES))
async def test_goal_at_write_a_changed_judgment_sends_nothing_by_its_name(
    write: str, when: str, change: str
) -> None:
    queued = await _queued(write)
    update, reason = _CHANGES[change]

    async def apply() -> None:
        if update is None:
            await queued.move(goal=None)
        else:
            await queued.edit_goal(**update)

    if when == "while_queued":
        await apply()
        result, writes = await queued.send()
    else:
        result, writes = await queued.send(during_gate=apply)
    await _assert_refused_up_to_the_record(queued, result, writes, reason)


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_a_new_admission_before_the_first_read_is_replaced(
    write: str,
) -> None:
    queued = await _queued(write)
    await queued.judge(observed_at=T0 + timedelta(seconds=30))
    result, writes = await queued.send()
    await _assert_refused_up_to_the_record(queued, result, writes, "goal_replaced")


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize(
    "moved", ["outbox_cleared", "competing_change_beat_a_clearing", "other_version"]
)
async def test_goal_at_write_a_moved_row_is_asked_again_then_sends_once(
    write: str, moved: str
) -> None:
    queued = await _queued(write)

    async def move() -> None:
        row = await queued.row()
        if moved == "outbox_cleared":
            await queued.move(landing=row.landing.model_copy(update={"outbox": ()}))
        elif moved == "competing_change_beat_a_clearing":
            _, version = await queued.store.load(queued.key)
            await queued.move(pr_state_etag="newer")
            # The clearing step read the older version, so its write is refused.
            assert not await queued.store.compare_and_set(queued.key, version, row)
        else:
            await queued.move(github_armed=row.github_armed)

    stale = []
    at = 0
    for attempt in range(1, 4):
        result, writes = await queued.send(between=move, after_seconds=at + 60)
        stale.append((queued.command, result))
        await _assert_refused_up_to_the_record(
            queued, result, writes, f"{_DENIED}: row_moved"
        )
        # Past the head-check poll interval, as the next asking is.
        at = attempt * 600
        await queued.ask_again(minutes=attempt * 10)
    assert len({command.correlation_id for command, _ in stale}) == 3

    # An old refusal never clears a later command, and an old delivery sends none.
    old_command, old_result = stale[0]
    await queued.settle(old_result)
    assert (await queued.row()).effect_in_flight is not None
    result, writes = await queued.send(command=old_command, after_seconds=at + 60)
    assert writes == []
    assert result.detail == f"{_DENIED}: dispatch_not_owned"

    _, writes = await queued.send(after_seconds=at + 60)
    assert len(writes) == 1


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_a_new_admitted_version_during_the_gate_is_row_moved(
    write: str,
) -> None:
    queued = await _queued(write)
    again = partial(queued.move, pr_state_etag="newer")
    result, writes = await queued.send(during_gate=again)
    # Moved before the second read, after the first: still admitted, still refused.
    await _assert_refused_up_to_the_record(
        queued, result, writes, f"{_DENIED}: row_moved"
    )


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_same_version_with_another_pending_identity(
    write: str,
) -> None:
    queued = await _queued(write)

    async def swap() -> None:
        raw, version = queued.store._rows[queued.key]
        payload = json.loads(raw)
        payload["effect_in_flight"]["sent_at"] = "2026-09-27T07:00:00Z"
        queued.store._rows[queued.key] = json.dumps(payload), version

    result, writes = await queued.send(between=swap)
    await _assert_refused_up_to_the_record(
        queued, result, writes, f"{_DENIED}: pending_identity_changed"
    )


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("read", [1, 2])
@pytest.mark.parametrize("fault", ["raises", "undecodable", "row_missing"])
async def test_goal_at_write_an_unread_authority_is_goal_unreadable(
    write: str, read: int, fault: str
) -> None:
    queued = await _queued(write)
    stored = landing_reader(queued.store)
    reads = 0

    async def load(key: str) -> tuple[str, int] | None:
        nonlocal reads
        reads += 1
        if reads != read:
            return await stored(key)
        if fault == "raises":
            raise ConnectionError("offline")
        return ("not a row", 1) if fault == "undecodable" else None

    result, writes = await queued.send(
        command_pending=partial(pending_command.is_command_pending, load=load)
    )
    assert writes == []
    expected = "goal_unreadable: read_failed"
    if fault == "row_missing":
        expected = (
            f"{_DENIED}: dispatch_not_owned"
            if read == 1
            else "goal_unreadable: row_missing"
        )
    assert result.detail == expected
    if read == 2:
        (moved,) = gate._transitions(await queued.settle(result))
        assert moved.withheld_reason == expected


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("failed", ["arm_gate", "gate_facts"])
async def test_goal_at_write_a_failed_gate_or_read_sends_nothing(
    write: str, failed: str
) -> None:
    queued = await _queued(write)

    async def broken() -> None:
        raise RuntimeError("the gate broke")

    if failed == "arm_gate":
        result, writes = await queued.send(during_gate=broken)
        assert result.detail == _DENIED
    else:
        result, writes = await queued.send(
            gate_facts_factory=lambda _: FixedGateFacts(raise_on_read=True)
        )
        assert result.detail == "ledger_holds_unknown"
    assert writes == []
    await queued.settle(result)
    again, writes = await queued.send()
    assert writes == [], "a second delivery after a refusal sends none"
    assert again.detail == f"{_DENIED}: dispatch_not_owned"


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_a_command_without_a_binding_is_refused(
    write: str,
) -> None:
    """A command and a flight as the version before the binding wrote them."""
    queued = await _queued(write)
    row = await queued.row()
    flight = row.effect_in_flight.model_copy(update={"goal_binding": None})
    await queued.move(effect_in_flight=flight)
    old = queued.command.model_copy(update={"goal_binding": None})
    result, writes = await queued.send(command=old)
    await _assert_refused_up_to_the_record(
        queued, result, writes, f"{_DENIED}: binding_missing"
    )


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_a_publisher_without_a_dispatch_is_refused(
    write: str,
) -> None:
    """The tick writer publishes arm and enqueue under a correlation of its own."""
    queued = await _queued(write)
    foreign = queued.command.model_copy(
        update={"correlation_id": uuid4(), "goal_binding": None}
    )
    result, writes = await queued.send(command=foreign)
    assert writes == []
    assert result.detail == f"{_DENIED}: dispatch_not_owned"
    assert await queued.settle(result) == []
    assert (await queued.row()).effect_in_flight is not None


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_an_uncertain_send_waits_for_reconciliation(
    write: str,
) -> None:
    """A crash before the clearing leaves one version; the row's evidence holds it."""
    queued = await _queued(write)
    raw, version = queued.store._rows[queued.key]
    payload = json.loads(raw)
    payload["failure_reason"] = "effect_answer_unknown"
    queued.store._rows[queued.key] = json.dumps(payload), version
    for _ in range(2):
        result, writes = await queued.send()
        assert writes == []
        assert result.detail == f"{_DENIED}: send_uncertain"
        assert await queued.settle(result) == []
    assert queued.store._rows[queued.key][1] == version
    assert (await queued.row()).effect_in_flight is not None


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_limit_two_reads_do_not_see_an_unrecorded_send(
    write: str,
) -> None:
    """The stated limit: a clearing never committed and no evidence in the row.

    Both reads give one version, so the same command is let through twice.
    """
    queued = await _queued(write)
    _, first = await queued.send()
    _, second = await queued.send()
    assert (len(first), len(second)) == (1, 1)


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_exact_age_is_still_valid(write: str) -> None:
    queued = await _queued(write)
    _, writes = await queued.send(after_seconds=_max_age())
    assert len(writes) == 1
    queued = await _queued(write)
    result, writes = await queued.send(after_seconds=_max_age() + 0.001)
    assert writes == []
    assert result.detail == f"{_UNKNOWN}: too_old"


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_too_old_during_the_last_read(write: str) -> None:
    queued = await _queued(write)
    now = [(T0 + timedelta(seconds=_max_age() - 1)).timestamp()]

    async def slow() -> None:
        now[0] += 2

    result, writes = await queued.send(between=slow, clock=lambda: now[0])
    await _assert_refused_up_to_the_record(
        queued, result, writes, f"{_UNKNOWN}: too_old"
    )


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_the_age_limit_is_read_again(
    write: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued = await _queued(write)
    limit = [timedelta(seconds=_max_age())]
    real = mutation_gate.load_contract_config
    monkeypatch.setattr(
        mutation_gate,
        "load_contract_config",
        lambda: replace(real(), goal_fact_max_age=limit[0]),
    )

    async def shorten() -> None:
        limit[0] = timedelta(seconds=30)

    result, writes = await queued.send(during_gate=shorten)
    assert writes == []
    assert result.detail == f"{_UNKNOWN}: too_old"


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_nothing_runs_between_the_decision_and_the_send(
    write: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    queued = await _queued(write)
    events: list[str] = []
    real_decide = write_authorization.decide_goal

    def decide(*args: Any, **kwargs: Any) -> Any:
        events.append("decided")
        return real_decide(*args, **kwargs)

    monkeypatch.setattr(write_authorization, "decide_goal", decide)

    class _Recording(FakeGithubLandingTransport):
        async def send(self, request: Any) -> Any:
            events.append("send")
            return await super().send(request)

    class _Log(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            events.append("log")

    def clock() -> float:
        events.append("clock")
        return (T0 + timedelta(seconds=60)).timestamp()

    handler = _Log(level=logging.DEBUG)
    logging.getLogger().addHandler(handler)
    caplog.set_level(logging.DEBUG)
    try:
        _, writes = await queued.send(
            transport=_Recording(_scenario(write)), clock=clock
        )
    finally:
        logging.getLogger().removeHandler(handler)
    assert len(writes) == 1
    decided = events.index("decided")
    assert events.count("decided") == 1
    assert events[decided - 1 : decided + 2] == ["clock", "decided", "send"]


class _Reply:
    """One HTTP answer as urllib hands it to the transport."""

    status = 200
    headers: ClassVar[dict[str, str]] = {
        "x-ratelimit-limit": "5000",
        "x-ratelimit-remaining": "4000",
        "x-ratelimit-used": "1000",
        "x-ratelimit-reset": "2000",
        "x-ratelimit-resource": "graphql",
    }

    def __init__(self, body: Any) -> None:
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Reply:
        return self

    def __exit__(self, *_: object) -> None:
        return None


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_limit_stale_between_thread_queue_and_network(
    write: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stated limit of the transport: a hold after the decision still sends.

    The call is handed to a worker thread. A judgment folded while it waits there
    is not asked about again.
    """
    queued = await _queued(write)
    events: list[str] = []
    replies = [_scenario(write).exchanges[0].response.body, {"data": {}}]
    real_to_thread = asyncio.to_thread
    real_decide = write_authorization.decide_goal

    def decide(*args: Any, **kwargs: Any) -> Any:
        events.append("decided")
        return real_decide(*args, **kwargs)

    async def paused(function: Any, *request: Any) -> Any:
        # The window read takes no argument; only the transport's call is held.
        if events and request:
            events.append("handed_off")
            await queued.judge(verdict="held")
            events.append("held")
        return await real_to_thread(function, *request)

    def urlopen(request: Any, timeout: float) -> _Reply:
        events.append("network")
        return _Reply(replies.pop(0))

    monkeypatch.setattr(write_authorization, "decide_goal", decide)
    monkeypatch.setattr(asyncio, "to_thread", paused)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    await queued.send(transport=UrllibGithubLandingTransport(SecretStr("fixture")))
    assert events == ["network", "decided", "handed_off", "held", "network"]


async def test_goal_at_write_an_enqueue_is_bound_to_its_judgment() -> None:
    queued = await _queued("enqueue")
    row = await queued.row()
    binding = queued.command.goal_binding
    assert binding is not None
    assert binding == row.effect_in_flight.goal_binding
    assert binding.judgment_id == judgment_identity(row.goal)
    assert binding.generation == row.dispatches


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_the_same_reader_switched_off_binds_no_more(
    write: str,
) -> None:
    """One switch, on and then off: the next dispatch is unbound and writes nothing."""
    settings = _Settings()
    queued = await _queued(write, settings)
    result, writes = await queued.send(
        gate_facts_factory=lambda _: FixedGateFacts(unreadable="offline")
    )
    assert writes == []
    await queued.settle(result)
    settings.write_goal_binding = False
    await queued.ask_again(minutes=10)
    assert queued.command.goal_binding is None
    result, writes = await queued.send(after_seconds=660)
    assert writes == []
    assert result.detail == f"{_DENIED}: binding_missing"


_AT = T0 + timedelta(seconds=30)
_HOLD = {
    "verdict": EnumPrLandingGoalVerdict.HELD,
    "reason": "out of scope",
    "observed_at": _AT,
}
_APPROVAL = {"observed_at": _AT}


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize(
    "arrival",
    [
        (_APPROVAL, _HOLD),
        (_HOLD, _APPROVAL),
        (_APPROVAL, _HOLD, _APPROVAL),
    ],
    ids=["hold_after", "approval_after", "approval_replayed"],
)
async def test_goal_at_write_a_hold_of_the_same_time_stays(
    write: str, arrival: tuple[dict[str, Any], ...]
) -> None:
    """Two answers of one head at one observation time: the hold, in either order."""
    queued = await _queued(write)
    for judgment in arrival:
        await queued.judge(**judgment)
    assert (await queued.row()).goal.verdict is EnumPrLandingGoalVerdict.HELD
    result, writes = await queued.send()
    await _assert_refused_up_to_the_record(queued, result, writes, "goal_held")


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_only_a_strictly_newer_observation_lifts_a_hold(
    write: str,
) -> None:
    queued = await _queued(write)
    await queued.judge(**_HOLD)
    await queued.judge(observed_at=_AT + timedelta(microseconds=1))
    assert (await queued.row()).goal.verdict is EnumPrLandingGoalVerdict.ADMITTED


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_an_identical_replay_changes_nothing(write: str) -> None:
    queued = await _queued(write)
    await queued.judge(**_APPROVAL)
    _, version = await queued.store.load(queued.key)
    await queued.judge(**_APPROVAL)
    assert (await queued.store.load(queued.key))[1] == version


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("fault", ["raises", "unset"])
async def test_goal_at_write_an_unread_age_limit_sends_nothing(
    write: str, fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is read again after the last row read; no value, no write."""
    queued = await _queued(write)
    real = mutation_gate.load_contract_config
    loads = 0

    def load_config() -> Any:
        nonlocal loads
        loads += 1
        if loads == 1:
            return real()
        if fault == "raises":
            raise ValueError("unreadable contract")
        return replace(real(), goal_fact_max_age=None)

    monkeypatch.setattr(mutation_gate, "load_contract_config", load_config)
    result, writes = await queued.send()
    await _assert_refused_up_to_the_record(
        queued, result, writes, "goal_unreadable: age_limit_unread"
    )


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("withdrawn", [False, True], ids=["allowed", "refused"])
async def test_goal_at_write_a_refusal_gives_no_hold_facts(
    write: str, withdrawn: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hold row is recorded on a write and is left out of a refusal."""
    queued = await _queued(write)
    hold = ModelPrLandingLedgerHold(
        hold_id="row-1",
        pr=f"{queued.command.repository.split('/')[-1]}#{queued.command.pr_number}",
    )
    answers: list[tuple[str | None, tuple[str, ...]]] = []
    real = handler_module.mutation_refusal

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        answers.append(await real(*args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(handler_module, "mutation_refusal", recorded)
    during = partial(queued.judge, verdict="held") if withdrawn else None
    _, writes = await queued.send(
        during_gate=during,
        gate_facts_factory=lambda _: FixedGateFacts(
            holds=(hold,), pass_every_head=True
        ),
    )
    if withdrawn:
        assert writes == []
        assert answers == [("goal_held", ())]
    else:
        assert len(writes) == 1
        assert answers == [(None, ("hold_row:row-1",))]


@pytest.mark.parametrize("write", WRITES)
async def test_goal_at_write_the_row_is_the_last_thing_read(
    write: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No file is opened and no row read between the last row read and the send."""
    queued = await _queued(write)
    events: list[str] = []
    stored = landing_reader(queued.store)
    real_open = Path.open

    async def load(key: str) -> tuple[str, int] | None:
        events.append("row")
        return await stored(key)

    def opened(self: Path, *args: Any, **kwargs: Any) -> Any:
        events.append("file")
        return real_open(self, *args, **kwargs)

    class _Recording(FakeGithubLandingTransport):
        async def send(self, request: Any) -> Any:
            events.append("send")
            return await super().send(request)

    monkeypatch.setattr(Path, "open", opened)
    _, writes = await queued.send(
        transport=_Recording(_scenario(write)),
        command_pending=partial(pending_command.is_command_pending, load=load),
    )
    assert len(writes) == 1
    assert "file" in events, "the contract is read through the watched call"
    last_row = len(events) - 1 - events[::-1].index("row")
    assert events[last_row:] == ["row", "send"]
