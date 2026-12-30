# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A page request is answered with the open runs of one page, on the declared topics (OMN-28637)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.services.service_handler_resolver import ServiceHandlerResolver
from omnibase_core.services.service_local_handler_ownership_query import (
    ServiceLocalHandlerOwnershipQuery,
)
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import _prepare_handler_wiring
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.topology import load_topology_profile

from omnimarket.models.function_generation import (
    ModelGenerationEarlierRunDue,
    ModelGenerationPageDue,
)
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)
from omnimarket.nodes import (
    node_function_generation_open_run_read_effect as node_package,
)
from omnimarket.nodes.node_function_generation_open_run_read_effect.handlers import (
    HandlerFunctionGenerationOpenRunRead,
)
from omnimarket.nodes.node_function_generation_open_run_read_effect.handlers import (
    handler_function_generation_open_run_read as overlay,
)
from omnimarket.nodes.node_function_generation_open_run_read_effect.handlers import (
    handler_function_generation_open_run_read as reader_module,
)

pytestmark = pytest.mark.unit

_NODES = Path(node_package.__file__).parents[1]
_CONTRACT = yaml.safe_load(
    (Path(node_package.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
)
_REDUCER = yaml.safe_load(
    (_NODES / "node_function_generation_reducer" / "contract.yaml").read_text(
        encoding="utf-8"
    )
)
_OPEN_RUN = UUID(int=1 << 100)
_ENDED_RUN = UUID(int=2 << 100)


_REF = "env:STAND_IN_DB_URL"


def _size(rows: int) -> ModelFunctionGenerationOpenRunsOverlay:
    return ModelFunctionGenerationOpenRunsOverlay(
        page_size=rows, database_url_secret_ref=_REF
    )


def _reader(rows: list[Any]) -> Any:
    async def read(secret_ref: str, after: str, limit: int) -> Sequence[Any]:
        return [r for r in rows if r.job_key > after][:limit]

    return read


async def test_a_page_names_its_open_runs_and_where_the_next_one_starts() -> None:
    rows = [
        reader_module.StoredRunKey("a", "OPEN", str(_OPEN_RUN)),
        reader_module.StoredRunKey("b", "COMPLETED", str(_ENDED_RUN)),
        reader_module.StoredRunKey("c", "OPEN", None),
    ]
    handler = HandlerFunctionGenerationOpenRunRead(
        settings=lambda: _size(2), reader=_reader(rows)
    )

    first = await handler.handle(ModelGenerationPageDue())
    second = await handler.handle(ModelGenerationPageDue(after=first.next_after))

    assert (first.run_ids, first.next_after) == ((_OPEN_RUN,), "b")
    assert (second.run_ids, second.next_after) == ((), "")


async def test_an_unread_page_size_reads_nothing_and_says_why() -> None:
    async def no_read(secret_ref: str, after: str, limit: int) -> Sequence[Any]:
        raise AssertionError("nothing is read without the stored page size")

    handler = HandlerFunctionGenerationOpenRunRead(
        settings=lambda: None, reader=no_read
    )

    found = await handler.handle(ModelGenerationPageDue(after="k"))

    assert (found.run_ids, found.next_after) == ((), "k")
    assert "unread" in found.unread
    assert overlay.load_search_settings(environ={}) is None


async def test_the_default_reader_reads_one_bounded_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, tuple[object, ...]]] = []

    class Connection:
        async def fetch(self, sql: str, *args: object) -> list[dict[str, str]]:
            asked.append((sql, args))
            return [{"job_key": "a", "state": "OPEN", "run_id": str(_OPEN_RUN)}]

        async def close(self) -> None:
            asked.append(("closed", ()))

    async def connect(dsn: str) -> Connection:
        assert dsn == "postgresql://stand-in"
        return Connection()

    monkeypatch.setenv("STAND_IN_DB_URL", "postgresql://stand-in")
    monkeypatch.setattr(reader_module.asyncpg, "connect", connect)

    page = await reader_module.read_page(_REF, "0", 5)

    assert [r.job_key for r in page] == ["a"]
    assert asked == [(reader_module.PAGE_SQL, ("0", 5)), ("closed", ())]


def test_the_request_and_the_answer_travel_on_their_declared_topics() -> None:
    asked = {e["event_type"]: e["topic"] for e in _REDUCER["published_events"]}
    said = {e["event_type"]: e["topic"] for e in _CONTRACT["published_events"]}
    assert (
        asked["GenerationPageDue"]
        == "onex.evt.omnimarket.function-generation-page-due.v1"
    )
    assert (
        asked["GenerationEarlierRunDue"]
        == "onex.evt.omnimarket.function-generation-earlier-run-due.v1"
    )
    assert _CONTRACT["event_bus"]["subscribe_topics"] == [
        asked["GenerationPageDue"],
        asked["GenerationEarlierRunDue"],
    ]
    assert (
        said["GenerationOpenRunsFound"]
        == "onex.evt.omnimarket.function-generation-open-runs-found.v1"
    )
    assert said["GenerationOpenRunsFound"] in _REDUCER["event_bus"]["subscribe_topics"]
    assert (
        said["GenerationEarlierRunFound"]
        == "onex.evt.omnimarket.function-generation-earlier-run-found.v1"
    )
    assert _CONTRACT["event_bus"]["publish_topics"] == [
        said["GenerationOpenRunsFound"],
        said["GenerationEarlierRunFound"],
    ]
    orchestrator = yaml.safe_load(
        (_NODES / "node_function_generation_orchestrator" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert (
        said["GenerationEarlierRunFound"]
        in orchestrator["event_bus"]["subscribe_topics"]
    )


async def _dispatch(route: int, request: Any) -> Any:
    """Wire one routed entry the way the pinned runtime does, and hand it the request."""
    (contract,) = discover_contracts_from_paths(
        [Path(node_package.__file__).parent / "contract.yaml"]
    ).contracts
    assert contract.handler_routing is not None
    prepared = _prepare_handler_wiring(
        contract=contract,
        entry=contract.handler_routing.handlers[route],
        dispatch_engine=MessageDispatchEngine(),
        resolver=ServiceHandlerResolver(),
        ownership_query=ServiceLocalHandlerOwnershipQuery(
            local_node_names=frozenset({contract.name})
        ),
        event_bus=EventBusInmemory(),
        container=ModelONEXContainer(),
        topology=load_topology_profile("local"),
    )
    assert prepared.dispatcher is not None
    return await prepared.dispatcher(
        ModelEventEnvelope(payload=request.model_dump(mode="json"))
    )


@pytest.mark.parametrize(
    ("route", "request_model", "answer"),
    [
        (
            0,
            ModelGenerationPageDue(after="k"),
            ("ModelGenerationOpenRunsFound", {"after": "k", "unread": ""}),
        ),
        (
            1,
            ModelGenerationEarlierRunDue(
                correlation_id=UUID(int=1),
                run_id=UUID(int=2),
                earlier_run_id=_ENDED_RUN,
            ),
            (
                "GenerationEarlierRunFound",
                {"earlier_run_id": _ENDED_RUN, "unread": "unknown earlier run"},
            ),
        ),
    ],
    ids=["page-due", "earlier-run-due"],
)
async def test_the_runtime_hands_each_request_to_its_handler_as_its_model(
    monkeypatch: pytest.MonkeyPatch,
    route: int,
    request_model: Any,
    answer: tuple[str, dict[str, Any]],
) -> None:
    class Connection:
        async def fetch(self, sql: str, *args: object) -> list[dict[str, str]]:
            return []

        async def fetchval(self, sql: str, *args: object) -> None:
            return None

        async def close(self) -> None:
            return None

    async def connect(dsn: str) -> Connection:
        return Connection()

    # The DSN is never connected to. It lets the projection arm be built, so a handler
    # wired there fails on the dict it is handed and not on the environment.
    for name in ("OMNIBASE_INFRA_DB_URL", "STAND_IN_DB_URL"):
        monkeypatch.setenv(name, "postgresql://probe@127.0.0.1:1/probe")
    monkeypatch.setattr(reader_module, "load_store_setting", lambda *_, **__: _size(5))
    monkeypatch.setattr(reader_module.asyncpg, "connect", connect)

    result = await _dispatch(route, request_model)

    assert result is not None
    (event,) = result.output_events
    name, fields = answer
    assert type(event).__name__ == name
    assert {key: getattr(event, key) for key in fields} == fields
