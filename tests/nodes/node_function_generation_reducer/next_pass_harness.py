# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The loop's nodes over a stored table, routed by their own contracts (OMN-28423).

Each message goes to every node whose contract declares its model, so a node may add a message
without any change here. The reducer's row is bound per dispatch as the runtime binds it, and a
written row is read back with its keys in the order a ``jsonb`` column returns them. A stored run
other than the dispatched one is reached only through the read effect's own database connection,
which reads this table. Tests run in the real test effect. A model call leaves the loop.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import yaml
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel

from omnimarket import nodes
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    ModelGenerationAnswered,
    ModelGenerationContract,
    ModelGenerationEnded,
    ModelGenerationPageDue,
    ModelGenerationRunRequest,
    ModelGenerationTaskRequested,
    ModelGenerationTick,
    ModelGenerationVerdict,
    ModelTestRunRequest,
    job_key_of,
)
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    StateIoCodec,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import AT, pinned

_REDUCER = "node_function_generation_reducer"
_READER = "node_function_generation_open_run_read_effect"
_NODES = (
    _REDUCER,
    "node_function_generation_orchestrator",
    _READER,
    "node_function_generation_test_effect",
)
_DSN_NAME = "OMN28423_STAND_IN_DB_URL"


def jsonb_order(value: object) -> object:
    """A JSON value with its object keys as ``jsonb`` returns them: shorter first, then by bytes."""
    if isinstance(value, dict):
        return {
            key: jsonb_order(value[key])
            for key in sorted(value, key=lambda k: (len(k.encode()), k.encode()))
        }
    if isinstance(value, list):
        return [jsonb_order(item) for item in value]
    return value


class _Record(dict[str, Any]):
    """A fetched row; a column asked under another name is the stored payload."""

    def __missing__(self, key: str) -> Any:
        return self["payload"]


class _Connection:
    """The database connection of the read effect, over the loop's table."""

    def __init__(self, loop: Loop) -> None:
        self._loop = loop
        self._decoded = False

    async def set_type_codec(self, *args: object, **kwargs: object) -> None:
        self._decoded = True

    async def fetch(self, sql: str, *args: object) -> list[_Record]:
        self._loop.queries.append((sql, args))
        wanted = {str(a) for a in args}
        found = []
        for key, payload in sorted(self._loop.rows.items()):
            row = json.loads(payload)
            run = row.get("run") or {}
            run_id = run.get("run_id")
            if "job_key >" in sql:
                if key <= str(args[0]):
                    continue
            elif key not in wanted and run_id not in wanted:
                continue
            found.append(
                _Record(
                    job_key=key,
                    state=row["state"],
                    run_id=run_id,
                    tenant_id=row.get("tenant_id", ""),
                    in_flight=False,
                    payload=row if self._decoded else payload,
                )
            )
        return found

    async def fetchrow(self, sql: str, *args: object) -> _Record | None:
        rows = await self.fetch(sql, *args)
        return rows[0] if rows else None

    async def fetchval(self, sql: str, *args: object) -> Any:
        row = await self.fetchrow(sql, *args)
        return None if row is None else row["payload"]

    async def close(self) -> None:
        return None


def _handlers(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[str, Any]]]:
    """Message model name to the handlers whose node contracts declare it."""
    given: dict[str, Any] = {
        "time_limit": lambda: ModelFunctionGenerationTestOverlay(
            test_timeout_seconds=600
        ),
        "settings": lambda: ModelFunctionGenerationOpenRunsOverlay(
            page_size=50, database_url_secret_ref=f"env:{_DSN_NAME}"
        ),
    }
    routes: dict[str, list[tuple[str, Any]]] = {}
    built: dict[str, Any] = {}
    for node in _NODES:
        path = Path(nodes.__file__).parent / node / "contract.yaml"
        contract = yaml.safe_load(path.read_text(encoding="utf-8"))
        for entry in contract["handler_routing"]["handlers"]:
            named = entry["handler"]
            cls = getattr(importlib.import_module(named["module"]), named["name"])
            if cls.__name__ not in built:
                accepted = inspect.signature(cls).parameters
                built[cls.__name__] = cls(
                    **{k: v for k, v in given.items() if k in accepted}
                )
            route = (node, built[cls.__name__])
            found = routes.setdefault(entry["event_model"]["name"], [])
            if route not in found:
                found.append(route)
    return routes


class Loop:
    """One table and the four nodes; ``rows`` is all that survives a message."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rows: dict[str, str] = {}
        self.queries: list[tuple[str, tuple[object, ...]]] = []
        self.seen: list[BaseModel] = []
        self.now = AT
        self.max_tries = 3
        self.hold_tests = False
        self.deaf_reader = False
        self.held: list[ModelTestRunRequest] = []
        self.read_answers: list[BaseModel] = []

        async def connect(*args: object, **kwargs: object) -> _Connection:
            return _Connection(self)

        monkeypatch.setenv(_DSN_NAME, "postgresql://stand-in")
        monkeypatch.setattr(asyncpg, "connect", connect)
        self._routes = _handlers(monkeypatch)
        orchestrator = self._routes["ModelGenerationRunRequest"][0][1]
        monkeypatch.setattr(orchestrator, "_clock", lambda: self.now)
        monkeypatch.setattr(orchestrator, "_limits", self._limits)

    def _limits(self) -> ModelFunctionGenerationOverlay:
        return ModelFunctionGenerationOverlay(
            max_tries_without_progress=self.max_tries,
            max_unserved_calls=2,
            max_call_wait_seconds=600,
            max_test_wait_seconds=1800,
        )

    def _reduce(self, handler: Any, message: Any) -> Any:
        key = message.job_key
        token = CONTEXTVAR_STATE_IO_ROWS.set({key: (self.rows.get(key), 0)})
        try:
            out = handler.handle(message)
            written = StateIoCodec().flush(key)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(token)
        if written is not None:
            self.rows[key] = json.dumps(jsonb_order(json.loads(written)))
        return out

    def _call(self, node: str, handler: Any, message: Any) -> list[BaseModel]:
        if node == _REDUCER:
            out = self._reduce(handler, message)
        else:
            out = handler.handle(message)
            if inspect.isawaitable(out):
                out = asyncio.run(out)
        if out is None:
            return []
        made = list(out) if isinstance(out, list) else [out]
        if node == _READER and not isinstance(message, ModelGenerationPageDue):
            self.read_answers.extend(made)
        return made

    def send(self, message: BaseModel) -> None:
        """Deliver one message and all that follows, up to the model calls.

        With ``hold_tests`` a test the message leads to waits; one sent here by itself runs.
        """
        queue: list[BaseModel] = [message]
        tests = 0
        while queue:
            assert tests < 40, "the loop sends tests without an end"
            item = queue.pop(0)
            self.seen.append(item)
            tests += isinstance(item, ModelTestRunRequest)
            held = isinstance(item, ModelTestRunRequest) and item is not message
            if held and self.hold_tests:
                self.held.append(item)
                continue
            # A node may publish its own subclass of a shared message (published_events);
            # the consumer reads it as the model its contract names, so the bases count.
            routed = next(
                (
                    self._routes[cls.__name__]
                    for cls in type(item).__mro__
                    if cls.__name__ in self._routes
                ),
                [],
            )
            for node, handler in routed:
                if (
                    node == _READER
                    and self.deaf_reader
                    and not isinstance(item, ModelGenerationPageDue)
                ):
                    continue
                queue.extend(self._call(node, handler, item))

    def run(
        self,
        run_id: UUID,
        data: dict[str, Any],
        frame: str,
        **named: object,
    ) -> None:
        """Send a run command. A field the request does not have is left out of it."""
        known = {
            k: v
            for k, v in named.items()
            if k in ModelGenerationRunRequest.model_fields
        }
        self.send(
            ModelGenerationRunRequest.model_validate(
                {
                    "correlation_id": run_id,
                    "emitted_at": AT,
                    "contract": pinned(data, frame),
                    "frame_source": frame,
                    **known,
                }
            )
        )

    def answer(
        self, call: ModelDelegationRequest, body: str, tokens: tuple[int, int] = (1, 1)
    ) -> None:
        name = self.asked()[call.correlation_id]
        head = f"def {name}("
        signature = next(
            line.split("`")[1]
            for line in call.prompt.splitlines()
            if line.startswith("Write the whole function") and head in line
        )
        content = f"```python\n{signature}\n    " + body.replace("\n", "\n    ")
        self.send(
            ModelGenerationAnswered(
                correlation_id=call.correlation_id,
                tenant_id="t",
                task_type="code_generation",
                model_used="recorded",
                endpoint_url="recorded",
                content=content + "\n```",
                quality_passed=True,
                quality_score=1.0,
                latency_ms=1,
                fallback_to_claude=False,
                prompt_tokens=tokens[0],
                completion_tokens=tokens[1],
                total_tokens=sum(tokens),
            )
        )

    def later(self, seconds: int) -> None:
        """A runtime tick that long after the start of the clock."""
        self.now = AT + timedelta(seconds=seconds)
        self.send(
            ModelGenerationTick(
                now=self.now,
                tick_id=UUID(int=seconds),
                sequence_number=seconds,
                scheduled_at=self.now,
                correlation_id=UUID(int=seconds + 1),
                scheduler_id="test",
                tick_interval_ms=1000,
            )
        )

    # -- what left the loop ---------------------------------------------------

    def of(self, run_id: UUID, kind: type[Any]) -> list[Any]:
        """The messages of one kind that belong to one run."""
        key = job_key_of(run_id)
        found = []
        for item in self.seen:
            if not isinstance(item, kind):
                continue
            own = getattr(item, "run_id", None) or item.correlation_id
            if job_key_of(own) == key:
                found.append(item)
        return found

    def calls(self, run_id: UUID) -> list[ModelDelegationRequest]:
        return self.of(run_id, ModelDelegationRequest)

    def asked(self) -> dict[UUID, str]:
        return {
            e.task_correlation_id: e.function
            for e in self.seen
            if isinstance(e, ModelGenerationTaskRequested)
        }

    def functions_asked(self, run_id: UUID) -> list[str]:
        names = self.asked()
        return [names[c.correlation_id] for c in self.calls(run_id)]

    def call(self, run_id: UUID, function: str) -> ModelDelegationRequest:
        """The latest call of one function."""
        names = self.asked()
        return [c for c in self.calls(run_id) if names[c.correlation_id] == function][
            -1
        ]

    def tests(self, run_id: UUID) -> list[ModelTestRunRequest]:
        return self.of(run_id, ModelTestRunRequest)

    def ends(self, run_id: UUID) -> list[ModelGenerationEnded]:
        return self.of(run_id, ModelGenerationEnded)

    def verdicts(self, run_id: UUID) -> list[ModelGenerationVerdict]:
        return self.of(run_id, ModelGenerationVerdict)

    def row(self, run_id: UUID) -> dict[str, Any]:
        return json.loads(self.rows[job_key_of(run_id)])

    def contract(self, run_id: UUID) -> ModelGenerationContract:
        return ModelGenerationContract.model_validate(
            self.row(run_id)["run"]["contract"]
        )
