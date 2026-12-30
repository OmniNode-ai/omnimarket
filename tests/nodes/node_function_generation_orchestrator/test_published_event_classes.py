# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each event the loop publishes has a class its own node declares, and reaches its real consumer (OMN-28637).

The messages travel the way the runtime carries them: the reducer through the ``state_io`` wrapper with its
in-row outbox (over a table in memory) and the applier of its contract, the orchestrator through the result
normaliser and that applier. A node hears a topic only when its own contract subscribes to it.
"""

from __future__ import annotations

import importlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import omnibase_infra.runtime.auto_wiring.handler_wiring as wiring
import pytest
import yaml
from omnibase_core.runtime.runtime_fanout_resolver import resolve_published_topic
from omnibase_infra.models.dispatch.model_dispatch_refusal import (
    select_dispatch_result_output_topic,
)
from omnibase_infra.runtime.auto_wiring.models import ModelHandlerRef
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_published_events_map,
)
from omnibase_infra.runtime.service_dispatch_result_applier import (
    build_contract_result_applier,
)
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.delegation.wire.model_token_limits import (
    DELEGATION_DEFAULT_MAX_TOKENS,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationCheckDue,
    ModelGenerationEarlierRunDue,
    ModelGenerationEarlierRunFound,
    ModelGenerationEnded,
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
    ModelGenerationReplyArrived,
    ModelGenerationRunAdmitted,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest as NodeDelegationRequest,
)
from omnimarket.nodes.node_function_generation_open_run_read_effect.handlers.handler_function_generation_open_run_read import (
    HandlerFunctionGenerationOpenRunRead,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers.handler_function_generation_orchestrator import (
    HandlerFunctionGenerationOrchestrator,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    HandlerFunctionGenerationReducer,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import (
    LoopBus,
    limits,
    tick,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    answer,
    run_request,
    run_tests,
)

pytestmark = pytest.mark.unit

_REDUCER = "node_function_generation_reducer"
_ORCHESTRATOR = "node_function_generation_orchestrator"
_READER = "node_function_generation_open_run_read_effect"
_EFFECT = "node_function_generation_test_effect"

_REDUCER_EVENTS = (
    ModelGenerationStateReduced,
    ModelGenerationCheckDue,
    ModelGenerationEarlierRunDue,
    ModelGenerationPageDue,
)
_ORCHESTRATOR_EVENTS = (
    ModelGenerationCallSent,
    ModelGenerationReplyArrived,
    ModelGenerationRunAdmitted,
    ModelDelegationRequest,
    ModelTestRunRequest,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
)
_OWN_TOPICS: dict[type[BaseModel], str] = {
    shared: f"onex.{kind}.{producer}.{name}.v1"
    for shared, kind, producer, name in (
        (
            ModelGenerationStateReduced,
            "evt",
            "omnimarket",
            "function-generation-state-reduced",
        ),
        (
            ModelGenerationEarlierRunDue,
            "evt",
            "omnimarket",
            "function-generation-earlier-run-due",
        ),
        (ModelGenerationCheckDue, "evt", "omnimarket", "function-generation-check-due"),
        (ModelGenerationPageDue, "evt", "omnimarket", "function-generation-page-due"),
        (ModelGenerationCallSent, "evt", "omnimarket", "function-generation-call-sent"),
        (
            ModelGenerationReplyArrived,
            "evt",
            "omnimarket",
            "function-generation-reply-arrived",
        ),
        (
            ModelGenerationRunAdmitted,
            "evt",
            "omnimarket",
            "function-generation-admitted",
        ),
        (ModelDelegationRequest, "cmd", "omnibase-infra", "delegation-request"),
        (
            ModelTestRunRequest,
            "cmd",
            "omnimarket",
            "function-generation-test-run-requested",
        ),
        (
            ModelGenerationTaskRequested,
            "evt",
            "omnimarket",
            "function-generation-task-requested",
        ),
        (ModelGenerationVerdict, "evt", "omnimarket", "function-generation-verdict"),
    )
}


def _path(node: str) -> Path:
    package = importlib.import_module(f"omnimarket.nodes.{node}")
    assert package.__file__ is not None
    return Path(package.__file__).parent / "contract.yaml"


def _contract(node: str) -> dict[str, Any]:
    return yaml.safe_load(_path(node).read_text(encoding="utf-8"))


def _event_name(shared: type[BaseModel]) -> str:
    return shared.__name__.removeprefix("Model")


def _topic(node: str, shared: type[BaseModel]) -> str:
    """The topic the contract's published_events map holds for the class: never a fallback."""
    declared = load_published_events_map(_path(node))
    assert _event_name(shared) in declared, f"{node} maps no {_event_name(shared)}"
    return declared[_event_name(shared)]


def _assert_own_class(event: BaseModel, node: str, shared: type[BaseModel]) -> None:
    cls = type(event)
    assert cls.__name__ == _event_name(shared), (
        f"{node} returned {cls.__name__}, not its own {_event_name(shared)}"
    )
    assert cls.__module__.startswith(f"omnimarket.nodes.{node}.models."), (
        f"{cls.__name__} is not declared by {node}: {cls.__module__}"
    )
    assert issubclass(cls, shared)
    # The lookup the outbox uses refuses an unmapped class instead of falling back.
    declared = load_published_events_map(_path(node))
    assert resolve_published_topic(declared, event) == _topic(node, shared)


class _Bus:
    def __init__(self) -> None:
        self.published: list[tuple[str, BaseModel]] = []
        self.down = False

    async def publish_envelope(
        self, envelope: Any, topic: str, key: bytes | None = None
    ) -> None:
        if self.down:
            raise ConnectionError("the bus is down")
        self.published.append((topic, envelope.payload))

    def take(self, topic: str) -> list[BaseModel]:
        taken = [p for t, p in self.published if t == topic]
        self.published = [(t, p) for t, p in self.published if t != topic]
        return taken


class _Table:
    """The state store's adapter surface with the in-row outbox, in memory."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def __call__(self, *_args: object, **_kwargs: object) -> _Table:
        return self

    async def recover_stale_rows(self) -> int:
        return 0

    async def load(self, cid: str) -> tuple[str, int] | None:
        row = self.rows.get(cid)
        return None if row is None else (row["payload_json"], row["version"])

    async def seed(self, cid: str, **row: Any) -> bool:
        if cid in self.rows:
            return False
        self.rows[cid] = {**row, "version": 0}
        return True

    async def cas_update(self, cid: str, *, expected_version: int, **row: Any) -> int:
        if self.rows[cid]["version"] != expected_version:
            return 0
        self.rows[cid] = {**row, "version": expected_version + 1}
        return 1

    async def select_recoverable_batches(self) -> list[dict[str, Any]]:
        return [
            {**row, "correlation_id": cid}
            for cid, row in self.rows.items()
            if row.get("in_flight") and row.get("pending_emissions")
        ]


class _Pool:
    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    def create(self, *_args: object, **_kwargs: object) -> object:
        raise AssertionError("the table in memory opened a pool")


def _applier(node: str, bus: _Bus) -> Any:
    contract = _contract(node)
    topics = contract["event_bus"]["publish_topics"]
    fallback = select_dispatch_result_output_topic(
        SimpleNamespace(  # the two fields the runtime's choice reads
            event_bus=SimpleNamespace(publish_topics=topics),
            terminal_event=contract.get("terminal_event"),
        )
    )
    return build_contract_result_applier(
        event_bus=bus,
        contract_path=_path(node),
        publish_topics=topics,
        output_topic=fallback,
        output_topic_map=load_published_events_map(_path(node)),
        allowed_output_topics=topics,
    )


class _Reducer:
    """The reducer as the runtime wires it; a new one over the same table is a restarted process."""

    def __init__(self, table: _Table, bus: _Bus) -> None:
        self.table, self.bus = table, bus
        contract = _contract(_REDUCER)
        self.routes = {
            h["event_model"]["name"]: h for h in contract["handler_routing"]["handlers"]
        }
        self.subscribed = contract["event_bus"]["subscribe_topics"]
        self.applier = _applier(_REDUCER, bus)
        handler = HandlerFunctionGenerationReducer()
        topics = load_published_events_map(_path(_REDUCER))
        self.callbacks = {
            name: wiring._make_stateful_dispatch_callback(
                handler,
                ModelHandlerRef(**route["event_model"]),
                contract["state_io"],
                event_bus=bus,
                output_topic_map=topics,
            )
            for name, route in self.routes.items()
        }

    async def hear(self, name: str, payload: BaseModel) -> None:
        topic = self.routes[name]["topic"]
        assert topic in self.subscribed, f"the reducer does not subscribe {topic}"
        result = await self.callbacks[name](
            {
                "payload": payload.model_dump(mode="json"),
                "__debug_trace": {"topic": topic},
            }
        )
        await self.applier.apply(result)

    def row(self, key: str) -> dict[str, Any]:
        return json.loads(self.table.rows[key]["payload_json"])


async def _orchestrate(request: BaseModel, bus: _Bus) -> list[BaseModel]:
    """The orchestrator's leg as the runtime publishes it; returns what its handler returned."""
    handler = HandlerFunctionGenerationOrchestrator(
        limits=limits, clock=lambda: AT + timedelta(seconds=1)
    )
    output = await handler.handle_async(request)
    result = wiring._normalize_handler_result(
        output, {"payload": request.model_dump(mode="json")}, type(request).__name__
    )
    await _applier(_ORCHESTRATOR, bus).apply(result)
    return list(output.events)


def _read_as(node: str, name: str, payload: BaseModel) -> BaseModel:
    """The payload as ``node`` parses it off the wire, by its contract's event model."""
    (route,) = [
        h
        for h in _contract(node)["handler_routing"]["handlers"]
        if h["event_model"]["name"] == name
    ]
    topic = route.get("topic") or _contract(node)["runtime_dispatch"]["command_topic"]
    assert topic in _contract(node)["event_bus"]["subscribe_topics"]
    model = importlib.import_module(route["event_model"]["module"])
    return getattr(model, name).model_validate_json(payload.model_dump_json())


@pytest.fixture
def stand(monkeypatch: pytest.MonkeyPatch) -> tuple[_Table, _Bus]:
    monkeypatch.setattr(wiring, "StateStoreAdapter", _Table())
    monkeypatch.setattr(wiring, "ProviderPostgresPool", _Pool)
    monkeypatch.setenv("OMNIBASE_INFRA_DB_URL", "postgresql://u:***REDACTED***@host/db")
    return wiring.StateStoreAdapter, _Bus()


@pytest.mark.parametrize(
    ("node", "shared"),
    [(_REDUCER, s) for s in _REDUCER_EVENTS]
    + [(_ORCHESTRATOR, s) for s in _ORCHESTRATOR_EVENTS],
    ids=lambda v: v if isinstance(v, str) else v.__name__,
)
def test_each_published_class_is_declared_with_its_own_topic(
    node: str, shared: type[BaseModel]
) -> None:
    topic = _topic(node, shared)
    assert topic == _OWN_TOPICS[shared]
    assert topic in _contract(node)["event_bus"]["publish_topics"]


async def test_the_reducer_events_reach_their_consumers(
    stand: tuple[_Table, _Bus],
) -> None:
    table, bus = stand
    reducer = _Reducer(table, bus)
    request = run_request()
    run_id = request.correlation_id
    await _orchestrate(request, bus)
    (admitted,) = bus.take(_topic(_ORCHESTRATOR, ModelGenerationRunAdmitted))
    await reducer.hear("ModelGenerationRunAdmitted", admitted)

    (reduced,) = bus.take(_topic(_REDUCER, ModelGenerationStateReduced))
    _assert_own_class(reduced, _REDUCER, ModelGenerationStateReduced)
    heard = _read_as(_ORCHESTRATOR, "ModelGenerationStateReduced", reduced)
    assert (heard.run_id, heard.open) == (run_id, True)
    (run_row,) = [k for k in table.rows if k != OPEN_RUNS_KEY]
    pending = set(reducer.row(run_row)["run"]["pending"])
    commands = {
        str(e.correlation_id)
        for e in heard.emissions
        if isinstance(e, ModelDelegationRequest | ModelTestRunRequest)
    }
    assert commands == pending != set()

    # The reducer hears its own state event and keeps the row of open runs from it.
    await reducer.hear("ModelGenerationStateReduced", reduced)
    assert reducer.row(OPEN_RUNS_KEY)["open_runs"] == [str(run_id)]

    await reducer.hear(
        "ModelGenerationOpenRunsFound", ModelGenerationOpenRunsFound(next_after="abc")
    )
    time = tick(AT + timedelta(seconds=2), 0)
    await reducer.hear("ModelGenerationTick", time)

    (check,) = bus.take(_topic(_REDUCER, ModelGenerationCheckDue))
    _assert_own_class(check, _REDUCER, ModelGenerationCheckDue)
    read = _read_as(_REDUCER, "ModelGenerationCheckDue", check)
    assert (read.run_id, read.now) == (run_id, time.now)

    (page,) = bus.take(_topic(_REDUCER, ModelGenerationPageDue))
    _assert_own_class(page, _REDUCER, ModelGenerationPageDue)
    asked: list[str] = []

    async def pages(_ref: str, after: str, _limit: int) -> list[Any]:
        asked.append(after)
        return []

    reader = HandlerFunctionGenerationOpenRunRead(
        settings=lambda: ModelFunctionGenerationOpenRunsOverlay(
            page_size=1, database_url_secret_ref="env:STAND_IN_DB_URL"
        ),
        reader=pages,
    )
    await reader.handle(_read_as(_READER, "ModelGenerationPageDue", page))
    assert asked == ["abc"]
    assert bus.published == [], "an event left on a topic that is not its own"

    # The wait ends for the one run: the check-due event is folded into its row.
    later = check.model_copy(update={"now": AT + timedelta(seconds=600)})
    await reducer.hear("ModelGenerationCheckDue", later)
    assert set(reducer.row(run_row)["run"]["pending"]) != pending


def _emitted() -> dict[type[BaseModel], BaseModel]:
    """One instance of every command and event a run emits, as the shared class."""
    bus = LoopBus()
    left = bus.deliver(run_request())
    seen: dict[type[BaseModel], BaseModel] = {}
    names: dict[str, str] = {}
    shared_classes = (
        ModelDelegationRequest,
        ModelTestRunRequest,
        ModelGenerationTaskRequested,
        ModelGenerationVerdict,
        ModelGenerationEnded,
    )
    while left and ModelGenerationEnded not in seen:
        for m in left:
            if isinstance(m, ModelGenerationTaskRequested):
                names[str(m.task_correlation_id)] = m.function
        item = left.pop(0)
        for shared in shared_classes:
            if isinstance(item, shared):
                seen[shared] = shared.model_validate_json(item.model_dump_json())
        if isinstance(item, ModelTestRunRequest):
            left.extend(bus.deliver(run_tests(item)))
        elif isinstance(item, ModelDelegationRequest):
            body = RIGHT[names[str(item.correlation_id)]]
            result = answer(item.correlation_id, body)
            left.extend(bus.deliver(_as_answered(result)))
    assert set(seen) == set(shared_classes)
    return seen


def _as_answered(result: BaseModel) -> ModelGenerationAnswered:
    return ModelGenerationAnswered.model_validate(result.model_dump())


async def test_the_orchestrator_events_reach_their_topics_with_every_field(
    stand: tuple[_Table, _Bus],
) -> None:
    _, bus = stand
    emitted = _emitted()
    state = ModelGenerationStateReduced(
        run_id=uuid4(), open=True, emissions=tuple(emitted.values())
    )
    returned = await _orchestrate(state, bus)

    for shared, source in emitted.items():
        (published,) = bus.take(_topic(_ORCHESTRATOR, shared))
        sent = source.model_dump(mode="json")
        if shared is ModelDelegationRequest:
            # Generation names no output limit, so the default is left off (OMN-18925).
            unsent_cap = sent.pop("max_tokens")
            assert unsent_cap == DELEGATION_DEFAULT_MAX_TOKENS
        assert published.model_dump(mode="json") == sent
        (event,) = [e for e in returned if isinstance(e, shared)]
        if shared is ModelGenerationEnded:
            continue  # the terminal event keeps the shared class
        _assert_own_class(event, _ORCHESTRATOR, shared)
        assert event.model_fields_set == source.model_fields_set
    _read_as(_EFFECT, "ModelTestRunRequest", emitted[ModelTestRunRequest])
    # The delegation node reads the request with its own model, which refuses an unknown field.
    asked = emitted[ModelDelegationRequest]
    assert isinstance(asked, ModelDelegationRequest)
    heard = NodeDelegationRequest.model_validate_json(asked.model_dump_json())
    assert (heard.prompt, heard.emitted_at) == (asked.prompt, asked.emitted_at)

    receipts = bus.take(_topic(_ORCHESTRATOR, ModelGenerationCallSent))
    assert len(receipts) == 2, "one receipt per command"
    for receipt in receipts:
        _assert_own_class(receipt, _ORCHESTRATOR, ModelGenerationCallSent)
        read = _read_as(_REDUCER, "ModelGenerationCallSent", receipt)
        assert (read.run_id, read.sent_at) == (state.run_id, AT + timedelta(seconds=1))
    assert bus.published == []


async def test_a_reply_and_an_admission_reach_the_reducer_with_every_field(
    stand: tuple[_Table, _Bus],
) -> None:
    _, bus = stand
    request = run_request()
    (admitted,) = await _orchestrate(request, bus)
    _assert_own_class(admitted, _ORCHESTRATOR, ModelGenerationRunAdmitted)
    read = _read_as(_REDUCER, "ModelGenerationRunAdmitted", admitted)
    assert (read.request, read.limits) == (request, limits())
    assert read.admitted_at == AT + timedelta(seconds=1)

    reply = _as_answered(answer(uuid4(), "body"))
    (arrived,) = await _orchestrate(reply, bus)
    _assert_own_class(arrived, _ORCHESTRATOR, ModelGenerationReplyArrived)
    heard = _read_as(_REDUCER, "ModelGenerationReplyArrived", arrived)
    assert heard.arrived_at == AT + timedelta(seconds=1)
    assert heard.reply.correlation_id == reply.correlation_id
    assert heard.reply.content == "body"


async def test_a_stored_event_is_published_after_a_restart(
    stand: tuple[_Table, _Bus],
) -> None:
    """The publish fails after the row is written; a restarted process rebuilds the event from the row."""
    table, bus = stand
    (admitted,) = await _orchestrate(run_request(), bus)
    bus.published.clear()
    bus.down = True
    with pytest.raises(Exception, match="publish-from-row failed"):
        await _Reducer(table, bus).hear("ModelGenerationRunAdmitted", admitted)
    ((key, row),) = table.rows.items()
    (entry,) = row["pending_emissions"]
    assert entry["class_name"] == "GenerationStateReduced"
    assert entry["module"].startswith(f"omnimarket.nodes.{_REDUCER}.models.")

    bus.down = False
    await _Reducer(table, bus).hear("ModelGenerationTick", tick(AT, 0))

    (reduced,) = bus.take(_topic(_REDUCER, ModelGenerationStateReduced))
    _assert_own_class(reduced, _REDUCER, ModelGenerationStateReduced)
    assert _read_as(_ORCHESTRATOR, "ModelGenerationStateReduced", reduced).emissions
    assert not table.rows[key]["in_flight"]


async def test_an_event_stored_under_the_shared_class_name_is_still_read(
    stand: tuple[_Table, _Bus],
) -> None:
    """A row written before the reducer declared its own classes still names the shared one."""
    table, bus = stand
    stored = ModelGenerationStateReduced(run_id=uuid4(), open=False)
    table.rows["before"] = {
        "tenant_id": "",
        "state": "COMPLETED",
        "in_flight": True,
        "payload_json": "{}",
        "version": 0,
        "pending_emissions": [
            {
                "module": type(stored).__module__,
                "class_name": type(stored).__name__,
                "payload": stored.model_dump(mode="json"),
                "index": 0,
                "causation_envelope_id": "before",
                "correlation_id": str(uuid4()),
                "tenant_id": "",
            }
        ],
    }

    await _Reducer(table, bus).hear("ModelGenerationTick", tick(AT, 0))

    (reduced,) = bus.take(_topic(_REDUCER, ModelGenerationStateReduced))
    assert type(reduced) is ModelGenerationStateReduced
    assert reduced.run_id == stored.run_id
    assert not table.rows["before"]["in_flight"]


def test_the_orchestrator_class_holds_every_field_of_the_shared_one() -> None:
    """Every field carries its own mark, so a field left behind shows even where its value is the default."""
    sources: list[BaseModel] = []
    for shared, source in _emitted().items():
        marks: dict[str, Any] = {name: object() for name in shared.model_fields}
        if "correlation_id" in marks:  # a receipt is made from it
            marks["correlation_id"] = source.__dict__["correlation_id"]
        sources.append(shared.model_construct(**marks))
    state = ModelGenerationStateReduced.model_construct(
        run_id=uuid4(), open=True, emissions=tuple(sources)
    )
    handler = HandlerFunctionGenerationOrchestrator(limits=limits, clock=lambda: AT)

    returned = handler.handle(state)

    for source in sources:
        (event,) = [e for e in returned if isinstance(e, type(source))]
        lost = [
            name
            for name in type(source).model_fields
            if getattr(event, name) is not getattr(source, name)
        ]
        assert lost == [], f"{type(source).__name__} lost {lost}"


async def test_open_run_membership_changes_keep_the_search_position(
    stand: tuple[_Table, _Bus],
) -> None:
    table, bus = stand
    reducer = _Reducer(table, bus)
    await reducer.hear(
        "ModelGenerationOpenRunsFound",
        ModelGenerationOpenRunsFound(next_after="cursor"),
    )
    run_id = uuid4()
    for is_open in (True, False):
        await reducer.hear(
            "ModelGenerationStateReduced",
            ModelGenerationStateReduced(run_id=run_id, open=is_open),
        )
        index = reducer.row(OPEN_RUNS_KEY)
        assert index["open_runs"] == ([str(run_id)] if is_open else [])
        assert index["page_after"] == "cursor"


async def test_failed_delegation_keeps_its_arrival_time(
    stand: tuple[_Table, _Bus],
) -> None:
    from omnimarket.models.function_generation import ModelGenerationUnanswered

    _, bus = stand
    failed = ModelGenerationUnanswered.model_validate(
        {
            **answer(uuid4(), "").model_dump(),
            "quality_passed": False,
            "failure_reason": "unserved",
        }
    )
    await _orchestrate(failed, bus)
    (arrived,) = bus.take(_topic(_ORCHESTRATOR, ModelGenerationReplyArrived))
    heard = _read_as(_REDUCER, "ModelGenerationReplyArrived", arrived)
    assert heard.arrived_at == AT + timedelta(seconds=1)
    assert heard.unanswered == failed


async def test_earlier_run_read_survives_the_state_outbox(
    stand: tuple[_Table, _Bus],
) -> None:
    from omnimarket.models.function_generation import job_key_of

    table, bus = stand
    previous = uuid4()
    request = run_request().model_copy(update={"continues_run_id": previous})
    (admitted,) = await _orchestrate(request, bus)
    reducer = _Reducer(table, bus)
    await reducer.hear("ModelGenerationRunAdmitted", admitted)
    (event,) = bus.take(_topic(_REDUCER, ModelGenerationEarlierRunDue))
    _assert_own_class(event, _REDUCER, ModelGenerationEarlierRunDue)
    due = _read_as(_READER, "ModelGenerationEarlierRunDue", event)
    assert due.earlier_run_id == previous
    assert (
        str(due.correlation_id)
        in reducer.row(job_key_of(request.correlation_id))["run"]["pending"]
    )
    reader = HandlerFunctionGenerationOpenRunRead(settings=lambda: None)
    refused = await reader.handle(due)
    assert refused.unread
    assert type(refused).__name__ == "GenerationEarlierRunFound"
    assert isinstance(refused, ModelGenerationEarlierRunFound)
    assert resolve_published_topic(
        load_published_events_map(_path(_READER)), refused
    ) == _topic(_READER, ModelGenerationEarlierRunFound)
    reply = _read_as(_ORCHESTRATOR, "ModelGenerationEarlierRunFound", refused)
    (arrived,) = await _orchestrate(reply, bus)
    await reducer.hear("ModelGenerationReplyArrived", arrived)
    outputs = bus.take(_topic(_REDUCER, ModelGenerationStateReduced))
    assert [s.open for s in outputs] == [True, False]
    assert str(previous) in outputs[-1].emissions[0].error
    await reducer.hear("ModelGenerationReplyArrived", arrived)
    assert not bus.take(_topic(_REDUCER, ModelGenerationStateReduced))
