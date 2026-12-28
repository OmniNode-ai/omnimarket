# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2 (OMN-27481): a declared host unit, not a job on the operator's computer, starts the capture.

The test starts from the capture node's own declaration and runs the chain it names: the installer
registry's unit, that unit's module, the serve command it builds, and the serve itself, which takes
two operator prompts off the bus and lands a raw row for each. Only the outer world is replaced: the bus is
in memory, the database is an in-memory table, and the model and the ledger reader answer locally.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.resources
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV
from omnimarket.models.model_node_trigger import INSTALLER_REGISTRY_NODE
from omnimarket.models.operator_capture import OPERATOR_PROMPT_KIND
from omnimarket.nodes.node_operator_capture_effect.handlers import (
    capture_ledger_host,
    ledger_read,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_serve import (
    load_operator_capture_topics,
)
from omnimarket.nodes.node_work_ledger_append_effect import serve_ledger
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
    database_flip,
)
from omnimarket.work_ledger_bus import cli

pytestmark = pytest.mark.unit

_NODE = "node_operator_capture_effect"
_UNIT = "work-ledger-serve-systemd"
_WORDS = "Always keep the raw words of this prompt."
# AC2 says "each operator prompt": a serve that stops after the first must not pass.
_PROMPTS = (_WORDS, "Keep the second prompt of the session too.")


class _Bus(EventBusInmemory):
    """The in-memory bus under the signature the serve subscribes with."""

    def __init__(self) -> None:
        super().__init__(environment="local", group="capture-trigger-test")
        self.topics: set[str] = set()

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
    ) -> Callable[[], Awaitable[None]]:
        unsubscribe = await super().subscribe(
            topic, on_message=on_message, group_id=group_id
        )
        self.topics.add(topic)
        return unsubscribe


class _Idle:
    """Stands for the parts of the serve that watch the deployment around it."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


class _Sink:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def accepted(self, landed: Any) -> None:
        self.rows.extend(landed.rows.splitlines())


def _contract(node: str) -> dict[str, Any]:
    text = importlib.resources.files(f"omnimarket.nodes.{node}").joinpath(
        "contract.yaml"
    )
    loaded: dict[str, Any] = yaml.safe_load(text.read_text())
    return loaded


def _no_prior_rows(*_args: object, **_kwargs: object) -> tuple[str, ...]:
    return ()


def _no_model(_lane: str | None) -> Callable[..., DelegateAnswer]:
    def answer(*_args: object) -> DelegateAnswer:
        return DelegateAnswer(None, None, "no model")

    return answer


def test_capture_has_a_declared_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = _contract(_NODE)["runtime_dispatch"].get("external_trigger", "")
    assert _UNIT in declared, "the capture contract names no unit that starts it"
    unit = _contract(INSTALLER_REGISTRY_NODE)["units"][_UNIT]
    assert unit["platform"] == "systemd", "the operator's Mac runs no systemd unit"
    assert unit["schedule"]["run_at_load"] is True

    overlay = tmp_path / "node_work_ledger_append_effect" / "overlay.yaml"
    overlay.parent.mkdir()
    overlay.write_text(
        yaml.safe_dump(
            {
                "schema_version": "service_writers.v1",
                "writers": [{"principal": "example-service-login", "why": "a test"}],
                "operator_principal": "example-operator",
            }
        )
    )
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path))
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", "h1")
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ONEX_OPERATOR_CAPTURE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv(database_flip.DB_URL_ENV, "postgresql://h1/none")
    monkeypatch.delenv("ONEX_OPERATOR_PROMOTION_LANE", raising=False)

    bus, sink = _Bus(), _Sink()
    real_handler = serve_ledger.database_serve_handler

    def table_handler(*args: Any) -> Any:
        handler = real_handler(*args)
        handler.bind_bus(InMemoryBusLedgerStore(), InMemoryBusLedgerJudge(), sink)
        return handler

    async def operator_says_two_prompts() -> None:
        topic = load_operator_capture_topics().prompts
        try:
            for _ in range(100):
                if topic in bus.topics:
                    break
                await asyncio.sleep(0.02)
            for number, words in enumerate(_PROMPTS, start=1):
                envelope = ModelEventEnvelope[dict[str, object]](
                    payload={
                        "session_id": "sess-op",
                        "content_kind": OPERATOR_PROMPT_KIND,
                        "content": words,
                        "prompt_id": f"prompt-{number}",
                        "said_at": f"2026-10-10T22:59:0{number}+00:00",
                    },
                    event_type="content.captured",
                )
                value = envelope.model_dump_json().encode()
                await bus.publish(topic, b"sess-op", value)
            for _ in range(250):
                if sum("kind=raw" in row for row in sink.rows) >= len(_PROMPTS):
                    break
                await asyncio.sleep(0.02)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    @contextlib.asynccontextmanager
    async def open_bus(**kwargs: object) -> AsyncIterator[_Bus]:
        await bus.start()
        said = asyncio.create_task(operator_says_two_prompts())
        try:
            yield bus
        finally:
            await said
            await bus.close()

    async def no_writers(*args: object) -> _Idle:
        return _Idle()

    monkeypatch.setattr(cli, "open_lab_run_bus", open_bus)
    monkeypatch.setattr(serve_ledger, "database_serve_handler", table_handler)
    monkeypatch.setattr(serve_ledger, "follow_overlay_writers", no_writers)
    monkeypatch.setattr(serve_ledger, "ServeModeFollower", _Idle)
    monkeypatch.setattr(serve_ledger, "ConsumeWatch", _Idle)
    monkeypatch.setattr(ledger_read, "bus_relevant_rows", _no_prior_rows)
    monkeypatch.setattr(
        capture_ledger_host,
        "onex_delegate_runner",
        _no_model,
    )

    module = importlib.import_module(unit["module"])
    previous = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as stopped:
            module.main([])
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert stopped.value.code == 0
    raw = [row for row in sink.rows if "kind=raw" in row]
    assert len(raw) == len(_PROMPTS), f"each prompt needs one raw row: {sink.rows}"
    for words in _PROMPTS:
        assert sum(words in row for row in raw) == 1, f"no raw row for: {words}"
