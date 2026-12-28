# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A landing command and its flight say which goal judgment they were made from (OMN-28612).

The repository, numbers and heads are invented.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

import omnimarket
from omnimarket.models.merge_sweep.model_merge_sweep_plan import (
    ModelMergeSweepLandingCommand,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.pending_command import (
    is_command_pending,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingGoalJudgedIngress,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    CONTRACT_PATH,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    match_in_flight,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
    decode_row,
    encode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import StateIoCodec
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from tests.chains.pr_landing.goal_binding_verdict import binding_differences
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    HEAD_2,
    KEY,
    PR,
    REPO,
    ArmingGate,
    FixedClassifier,
    admit_goal,
    answer,
    check_run,
    landing_reader,
    later,
    only_request,
    passing_gate_facts,
    pr_fact,
    prompt,
    reconcile,
    requests_in,
)
from tests.unit.nodes.node_pr_landing_watcher_facts_effect.test_goal_rule_missing_omn_28625 import (
    NOT_LOADED,
    RULE,
    SCOPE,
    TOPIC,
    _entry,
    _Unit,
)

pytestmark = pytest.mark.unit

_ARM = EnumPrLandingGithubOperation.ARM_AUTO_MERGE
_FIELD = "goal_binding"
_JUDGMENT = "3f2c1b0a-9d8e-4c7b-a6f5-e4d3c2b1a090"
_BINDING: dict[str, Any] = {
    "generation": 3,
    "judgment_id": _JUDGMENT,
    "repository": REPO,
    "pr_number": PR,
    "head_sha": HEAD_1,
}


class _Store:
    """The settings store as a test states it: a document, nothing, or no answer."""

    def __init__(
        self, document: Mapping[str, object] | None = None, *, broken: bool = False
    ) -> None:
        self.document = document
        self.broken = broken

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        if self.broken:
            msg = "the store does not answer"
            raise ConnectionError(msg)
        return None if self.document is None else {"document": dict(self.document)}


def _switch(
    document: Mapping[str, object] | None = None, *, broken: bool = False
) -> Any:
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        HandlerPrLandingGoalBinding as StoredGoalBindingSwitch,
    )

    return StoredGoalBindingSwitch(store=_Store(document, broken=broken), environ={})


def _on() -> Any:
    return _switch({"write_goal_binding": True})


def _handler(
    store: InMemoryPrLandingRowStore, **kwargs: Any
) -> HandlerPrLandingOrchestrator:
    return HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=ArmingGate(),
        classifier=FixedClassifier(),
        gate_facts=passing_gate_facts(),
        store=store,
        **kwargs,
    )


async def _to_green(handler: HandlerPrLandingOrchestrator) -> Any:
    """Drive a fresh row to the head-check answer that arms; return that answer."""
    read = only_request(await handler.handle(prompt()))
    checks = only_request(await handler.handle(answer(read, pr_state=pr_fact())))
    await admit_goal(handler, REPO, PR, HEAD_1)
    return answer(checks, check_runs=(check_run("ci", 1, 1),))


async def _armed(
    store: InMemoryPrLandingRowStore, **kwargs: Any
) -> tuple[HandlerPrLandingOrchestrator, ModelPrLandingGithubRequest, Any]:
    handler = _handler(store, **kwargs)
    green = await _to_green(handler)
    command = only_request(await handler.handle(green))
    assert command.operation is _ARM
    return handler, command, green


async def _row(store: InMemoryPrLandingRowStore) -> Any:
    row, _ = await store.load(KEY)
    assert row is not None
    return row


async def _payload(store: InMemoryPrLandingRowStore) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(encode_row(await _row(store)))
    return payload


def _bytes(command: ModelPrLandingGithubRequest) -> dict[str, Any]:
    wire: dict[str, Any] = json.loads(command.model_dump_json())
    return wire


def _bound(payload: dict[str, Any], binding: dict[str, Any]) -> str:
    payload["effect_in_flight"][_FIELD] = binding
    return json.dumps(payload)


_BAD = {
    **{
        f"no_{key}": {k: v for k, v in _BINDING.items() if k != key} for key in _BINDING
    },
    "short_head": {**_BINDING, "head_sha": HEAD_1[:12]},
    "other_repository": {**_BINDING, "repository": "OmniNode-ai/omnidash"},
    "other_number": {**_BINDING, "pr_number": PR + 1},
    "other_head": {**_BINDING, "head_sha": HEAD_2},
    "row_version": {**_BINDING, "row_version": 4},
    "empty": {},
}


# ----------------------------------------------------------------- AC1: readers


async def test_goal_binding_is_read_before_it_is_written_by_row_and_command() -> None:
    store = InMemoryPrLandingRowStore()
    _, command, _ = await _armed(store)

    row = decode_row(_bound(await _payload(store), _BINDING))
    bound = ModelPrLandingGithubRequest.model_validate(
        {**_bytes(command), _FIELD: _BINDING}
    )

    assert row.effect_in_flight is not None
    assert row.effect_in_flight.goal_binding is not None
    assert row.effect_in_flight.goal_binding.model_dump(mode="json") == _BINDING
    assert bound.goal_binding == row.effect_in_flight.goal_binding
    assert decode_row(encode_row(row)) == row


async def test_goal_binding_is_read_before_it_is_written_old_records_are_unbound() -> (
    None
):
    store = InMemoryPrLandingRowStore()
    handler, command, _ = await _armed(store)
    old_row = await _payload(store)
    assert _FIELD not in old_row["effect_in_flight"]

    row = decode_row(json.dumps(old_row))
    read = ModelPrLandingGithubRequest.model_validate_json(command.model_dump_json())
    # A late delivery: the answer to a command from before still applies.
    await handler.handle(answer(command))

    assert row.effect_in_flight is not None
    assert row.effect_in_flight.goal_binding is None
    assert read.goal_binding is None
    assert (await _row(store)).effect_in_flight is None


@pytest.mark.parametrize("name", sorted(_BAD))
async def test_goal_binding_is_read_before_it_is_written_and_a_bad_one_is_refused(
    name: str,
) -> None:
    store = InMemoryPrLandingRowStore()
    _, command, _ = await _armed(store)
    payload = await _payload(store)
    # The control: the same bytes with the whole binding are read.
    decode_row(_bound(json.loads(json.dumps(payload)), _BINDING))
    ModelPrLandingGithubRequest.model_validate({**_bytes(command), _FIELD: _BINDING})

    with pytest.raises(ValidationError):
        decode_row(_bound(payload, _BAD[name]))
    with pytest.raises(ValidationError):
        ModelPrLandingGithubRequest.model_validate(
            {**_bytes(command), _FIELD: _BAD[name]}
        )


# ----------------------------------------------------------------- AC2: setting


@pytest.mark.parametrize(
    "state",
    [
        "unset",
        "no_store",
        "unreadable",
        "empty_document",
        "not_a_boolean",
        "off",
        "default_handler",
    ],
)
async def test_goal_binding_setting_not_on_leaves_the_field_out(
    state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        HandlerPrLandingGoalBinding as StoredGoalBindingSwitch,
    )

    if state in ("no_store", "default_handler"):
        for name in ("ONEX_SETTINGS_STORE_URL", "ONEX_SKILL_OVERLAY_ROOTS"):
            monkeypatch.delenv(name, raising=False)
    switches = {
        "unset": lambda: _switch(None),
        "no_store": lambda: StoredGoalBindingSwitch(store=None, environ={}),
        "unreadable": lambda: _switch(broken=True),
        "empty_document": lambda: _switch({}),
        "not_a_boolean": lambda: _switch({"write_goal_binding": "true"}),
        "off": lambda: _switch({"write_goal_binding": False}),
    }
    kwargs = (
        {} if state == "default_handler" else {"goal_binding_switch": switches[state]()}
    )
    store = InMemoryPrLandingRowStore()

    _, command, _ = await _armed(store, **kwargs)

    assert _FIELD not in command.model_dump_json()
    assert _FIELD not in encode_row(await _row(store))


def _reader_from_before() -> type[BaseModel]:
    """The command reader without the field, refusing unknown keys as it did."""
    fields: dict[str, Any] = {
        name: (Any, None)
        for name in ModelPrLandingGithubRequest.model_fields
        if name != _FIELD
    }
    return create_model(
        "CommandReaderFromBefore", __config__=ConfigDict(extra="forbid"), **fields
    )


async def test_goal_binding_setting_switched_off_keeps_bound_records_readable() -> None:
    store = InMemoryPrLandingRowStore()
    _, bound, _ = await _armed(store, goal_binding_switch=_on())
    bound_wire = bound.model_dump_json()
    later_handler = _handler(
        store, goal_binding_switch=_switch({"write_goal_binding": False})
    )

    row = await _row(store)
    read = ModelPrLandingGithubRequest.model_validate_json(bound_wire)
    await later_handler.handle(answer(read))

    assert row.effect_in_flight.goal_binding is not None
    assert read.goal_binding == row.effect_in_flight.goal_binding
    assert (await _row(store)).effect_in_flight is None

    # The way back: the reader from before takes unbound bytes, not bound ones.
    before = _reader_from_before()
    unbound_store = InMemoryPrLandingRowStore()
    _, unbound, _ = await _armed(
        unbound_store, goal_binding_switch=_switch({"write_goal_binding": False})
    )
    before.model_validate_json(unbound.model_dump_json())
    with pytest.raises(ValidationError):
        before.model_validate_json(bound_wire)


def test_goal_binding_setting_is_named_in_the_contract_and_holds_no_value() -> None:
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        GOAL_BINDING_OVERLAY_ID,
    )

    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    setting = contract["landing_goal_binding"]["setting"]
    writer = CONTRACT_PATH.parents[1] / "node_overlay_setting_set_effect/contract.yaml"
    (row,) = [
        r
        for r in yaml.safe_load(writer.read_text(encoding="utf-8"))["settable_settings"]
        if r["overlay_id"] == GOAL_BINDING_OVERLAY_ID
    ]

    assert set(setting) == {"overlay_id", "key", "type", "meaning"}
    assert setting["overlay_id"] == GOAL_BINDING_OVERLAY_ID
    assert (setting["key"], setting["type"]) == (row["key"], "boolean")
    assert row["first_document"] == {}


# ----------------------------------------------------------------- AC3: writer


def _failed(command: ModelPrLandingGithubRequest) -> ModelPrLandingGithubFailedIngress:
    return ModelPrLandingGithubFailedIngress.model_validate(
        {
            "correlation_id": command.correlation_id,
            "operation": command.operation,
            "mode": command.mode,
            "repository": command.repository,
            "pr_number": command.pr_number,
            "head_sha": command.head_sha,
            "reason": "landing_identity_not_app",
            "detail": "refused before the write",
            "http_status": None,
            "quota": None,
        }
    )


async def test_goal_binding_of_the_winning_dispatch_is_one_in_command_and_flight() -> (
    None
):
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        judgment_identity,
    )

    store = InMemoryPrLandingRowStore()
    _, command, _ = await _armed(store, goal_binding_switch=_on())
    row = await _row(store)
    binding = command.goal_binding

    assert binding is not None
    assert row.effect_in_flight.goal_binding == binding
    assert binding.generation == row.dispatches
    assert binding.judgment_id == judgment_identity(row.goal)
    assert (binding.repository, binding.pr_number, binding.head_sha) == (
        REPO,
        PR,
        HEAD_1,
    )


async def test_goal_binding_of_the_winning_dispatch_reads_and_companions_have_none() -> (
    None
):
    handler = _handler(InMemoryPrLandingRowStore(), goal_binding_switch=_on())
    emitted = await handler.handle(prompt())

    assert only_request(emitted).goal_binding is None


async def test_goal_binding_of_the_winning_dispatch_new_one_gets_a_new_generation() -> (
    None
):
    store = InMemoryPrLandingRowStore()
    handler, first, _ = await _armed(store, goal_binding_switch=_on())

    await handler.handle(_failed(first))
    read = only_request(await handler.handle(reconcile(later(3))))
    checks = only_request(await handler.handle(answer(read, pr_state=pr_fact())))
    await admit_goal(handler, REPO, PR, HEAD_1, at=later(3))
    second = only_request(
        await handler.handle(answer(checks, check_runs=(check_run("ci", 1, 1),)))
    )

    assert first.goal_binding is not None
    assert second.operation is _ARM
    assert second.goal_binding is not None
    assert second.goal_binding.generation > first.goal_binding.generation
    assert second.goal_binding.judgment_id != first.goal_binding.judgment_id
    assert (await _row(store)).effect_in_flight.goal_binding == second.goal_binding


async def test_goal_binding_of_the_winning_dispatch_survives_redelivery_and_restart() -> (
    None
):
    store = InMemoryPrLandingRowStore()
    handler, command, green = await _armed(store, goal_binding_switch=_on())
    committed = encode_row(await _row(store))

    # The same answer again: no second dispatch, no new generation.
    assert requests_in(await handler.handle(green)) == []
    assert encode_row(await _row(store)) == committed
    # A restart between the commit and the clearing of the outbox.
    restarted = _handler(store, goal_binding_switch=_on())
    assert requests_in(await restarted.handle(reconcile(later(1)))) == []
    flight = (await _row(store)).effect_in_flight
    assert flight.goal_binding == command.goal_binding
    # A lost clearing step publishes the committed bytes again, and the runtime
    # codec and its recovery note keep the binding.
    again = ModelPrLandingGithubRequest.model_validate_json(command.model_dump_json())
    assert again == command
    codec = StateIoCodec()
    recovered = json.loads(committed)
    recovered["failure_reason"] = "effect_answer_unknown"
    row = codec.decode(json.dumps(recovered))
    assert row.effect_in_flight is not None
    assert row.effect_in_flight.goal_binding == command.goal_binding
    assert codec.decode(codec.encode(row)) == row


async def test_goal_binding_of_the_winning_dispatch_ignores_a_later_judgment() -> None:
    store = InMemoryPrLandingRowStore()
    handler, command, _ = await _armed(store, goal_binding_switch=_on())

    await admit_goal(handler, REPO, PR, HEAD_1, at=later(1))
    row = await _row(store)

    assert row.goal.observed_at == later(1)
    assert row.effect_in_flight.goal_binding == command.goal_binding


class _RacingStore(InMemoryPrLandingRowStore):
    """Lets a competing leg commit first, so the next write loses its race."""

    competitor: Any = None

    async def compare_and_set(self, key: str, expected_version: int, row: Any) -> bool:
        if self.competitor is not None:
            competitor, self.competitor = self.competitor, None
            await competitor()
        return await super().compare_and_set(key, expected_version, row)


async def test_goal_binding_of_the_winning_dispatch_only_the_race_winner_stands() -> (
    None
):
    store = _RacingStore()
    loser = _handler(store, goal_binding_switch=_on())
    winner = _handler(store, goal_binding_switch=_on())
    green = await _to_green(loser)
    lost_judgment = (await _row(store)).goal
    won: list[Any] = []

    async def compete() -> None:
        await admit_goal(winner, REPO, PR, HEAD_1, at=later(0.5))
        won.extend(await winner.handle(green.model_copy()))

    store.competitor = compete
    lost = await loser.handle(green)
    row = await _row(store)
    command = only_request(won)

    assert requests_in(lost) == []
    assert command.goal_binding is not None
    assert row.effect_in_flight.goal_binding == command.goal_binding
    assert command.goal_binding.generation == row.dispatches
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        judgment_identity,
    )

    assert command.goal_binding.judgment_id == judgment_identity(row.goal)
    assert command.goal_binding.judgment_id != judgment_identity(lost_judgment)


@pytest.mark.parametrize("on", [True, False])
async def test_goal_binding_of_the_winning_dispatch_is_what_the_effect_matches(
    on: bool,
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, goal_binding_switch=_switch({"write_goal_binding": on}))
    policy = pr_fact().model_copy(
        update={"base_sha": "a" * 40, "mergeable_state": "clean"}
    )
    read = only_request(await handler.handle(prompt()))
    checks = only_request(await handler.handle(answer(read, pr_state=policy)))
    await admit_goal(handler, REPO, PR, HEAD_1)
    green = answer(checks, check_runs=(check_run("ci", 1, 1),))
    command = only_request(await handler.handle(green))
    load = landing_reader(store)
    from omnimarket.models.pr_landing_goal.model_pr_landing_goal_binding import (
        ModelPrLandingGoalBinding,
    )

    other = ModelPrLandingGoalBinding.model_validate_json(json.dumps(_BINDING))
    unlike = command.model_copy(update={"goal_binding": None if on else other})

    # An unbound command is refused by its own name, never guessed (OMN-20866).
    answered = await is_command_pending(command, policy, load=load)
    assert answered.refusal == (
        None if on else "mutation_not_authorized: binding_missing"
    )
    assert not await is_command_pending(unlike, policy, load=load)
    # The reply carries no binding and still settles a bound flight.
    await handler.handle(answer(command))
    assert (await _row(store)).effect_in_flight is None


@pytest.mark.parametrize("note", ["stale_in_flight_recovery", "effect_answer_unknown"])
async def test_goal_binding_setting_off_leaves_nothing_after_a_recovery(
    note: str,
) -> None:
    store = InMemoryPrLandingRowStore()
    await _armed(store, goal_binding_switch=_switch({"write_goal_binding": False}))
    payload = await _payload(store)
    payload["failure_reason"] = note

    written = StateIoCodec().encode(StateIoCodec().decode(json.dumps(payload)))

    assert _FIELD.encode() not in written


def _unowned_commands() -> list[BaseModel]:
    """A command of a publisher with no dispatch of its own, direct and nested."""
    command = ModelPrLandingGithubRequest.model_validate(
        {
            "correlation_id": str(uuid4()),
            "operation": "update_branch",
            "mode": "dry_run",
            "repository": REPO,
            "pr_number": PR,
            "head_sha": HEAD_1,
        }
    )
    nested = ModelMergeSweepLandingCommand(
        request=command, idempotency_key="k", reason="behind"
    )
    return [command, nested]


def test_goal_binding_setting_reaches_no_publisher_without_a_dispatch() -> None:
    source = Path(omnimarket.__file__).parent
    publishers = (
        "nodes/node_landing_ready_limit_effect/adapters/ready_limit_adapters.py",
        "nodes/node_merge_override_alarm_effect/handlers/handler_merge_override_alarm.py",
        "nodes/node_pr_lifecycle_orchestrator/handlers/handler_ci_red_triage.py",
        "nodes/node_merge_sweep_plan_compute/handlers/handler_merge_sweep_plan.py",
        "nodes/node_pr_landing_tick_orchestrator/handlers/tick_github_writer.py",
    )

    # None of them reads the setting or names the field, so the switch cannot reach them.
    for name in publishers:
        text = (source / name).read_text(encoding="utf-8")
        assert "ModelPrLandingGithubRequest" in text, name
        assert _FIELD not in text, name
    for command in _unowned_commands():
        assert _FIELD not in command.model_dump_json()


def test_goal_binding_of_the_winning_dispatch_two_passes_of_one_id_differ() -> None:
    from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
        judgment_identity,
    )

    first = ModelPrLandingGoalJudged(
        correlation_id=uuid4(),
        repository=REPO,
        pr_number=PR,
        head_sha=HEAD_1,
        verdict="admitted",
        observed_at=later(0),
    )
    again = first.model_copy(update={"observed_at": later(1)})

    assert judgment_identity(first) == judgment_identity(first.model_copy())
    assert judgment_identity(first) != judgment_identity(again)


# ------------------------------------------------- the hold of a missing goal rule


@pytest.mark.parametrize("loaded", [False, True], ids=["no_rule", "rule_loaded"])
def test_goal_binding_with_no_goal_rule_loaded_sends_no_command_and_binds_nothing(
    loaded: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The watcher facts program's own judgment is fed to the orchestrator."""
    unit = _Unit(tmp_path, monkeypatch, capsys, caplog)
    passed = unit.run(
        {KEY: _entry(PR, head=HEAD_1, repo="omnimarket")},
        rule=RULE if loaded else None,
        scope=SCOPE if loaded else None,
        topic=True,
        repository="omnimarket",
    )
    [judgment] = [e["event"] for e in passed.events if e["topic"] == TOPIC]

    async def _drive() -> tuple[list[Any], Any]:
        store = InMemoryPrLandingRowStore()
        handler = _handler(store, goal_binding_switch=_on())
        read = only_request(await handler.handle(prompt()))
        checks = only_request(await handler.handle(answer(read, pr_state=pr_fact())))
        judged = ModelPrLandingGoalJudgedIngress.model_validate(judgment)
        assert requests_in(await handler.handle(judged)) == []
        green = answer(checks, check_runs=(check_run("ci", 1, 1),))
        emitted = await handler.handle(green)
        row, _ = await store.load(KEY)
        return emitted, row

    emitted, row = asyncio.run(_drive())
    sent = requests_in(emitted)
    arms = [command for command in sent if command.operation is _ARM]

    if loaded:
        [command] = arms
        assert command.goal_binding is not None
        assert row.effect_in_flight is not None
        assert row.effect_in_flight.goal_binding == command.goal_binding
        return
    assert arms == []
    reasons = [getattr(event, "withheld_reason", None) for event in emitted]
    assert any(NOT_LOADED in (reason or "") for reason in reasons)
    assert f'"{_FIELD}"' not in encode_row(row)
    assert all(_FIELD not in _bytes(command) for command in sent)


# -------------------------------------- planted faults, each red by its own reason


@pytest.mark.parametrize(
    ("fault", "reasons"),
    [
        ("binding_lost", ["missing in flight"]),
        ("another_judgment", ["differs: judgment_id"]),
        ("old_row", ["missing in command", "missing in flight"]),
        ("two_dispatches", ["differs: generation", "differs: judgment_id"]),
    ],
)
async def test_goal_binding_planted_fault_is_red_by_its_own_reason(
    fault: str, reasons: list[str]
) -> None:
    """Two real dispatches of one pull request, then one planted fault."""
    store = InMemoryPrLandingRowStore()
    handler, first, _ = await _armed(store, goal_binding_switch=_on())
    await handler.handle(_failed(first))
    read = only_request(await handler.handle(reconcile(later(3))))
    checks = only_request(await handler.handle(answer(read, pr_state=pr_fact())))
    await admit_goal(handler, REPO, PR, HEAD_1, at=later(3))
    second = only_request(
        await handler.handle(answer(checks, check_runs=(check_run("ci", 1, 1),)))
    )
    payload = await _payload(store)
    command = _bytes(second)
    intact = binding_differences(command, payload["effect_in_flight"], True)
    assert intact == []

    if fault == "binding_lost":
        del payload["effect_in_flight"][_FIELD]
    elif fault == "another_judgment":
        payload["effect_in_flight"][_FIELD]["judgment_id"] = _JUDGMENT
    elif fault == "old_row":
        del payload["effect_in_flight"][_FIELD]
        del command[_FIELD]
    else:
        command = _bytes(first) | {"correlation_id": str(second.correlation_id)}

    assert binding_differences(command, payload["effect_in_flight"], True) == reasons
    # The product's own matcher takes the planted pair only when both are unbound.
    matched = match_in_flight(
        decode_row(json.dumps(payload)),
        ModelPrLandingGithubRequest.model_validate(command),
    )
    assert (matched is not None) is (fault == "old_row")
