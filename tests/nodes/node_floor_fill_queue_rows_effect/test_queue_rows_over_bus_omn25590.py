# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25590: a host with no store address loads the queue over the bus, and the runtime's node writes the rows.

The bus is faked at the opener. Its command topic is answered by the queue rows node's own handler, with the reply
naming the command's envelope as the runtime's result applier does. A crash is answered as the runtime's boundary
answers it: on the failure topic, naming the correlation and no envelope.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.errors import InfraConnectionError

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.overlay_store import bus_opener, declared_source
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

_PACKAGE = "omnimarket.nodes.node_floor_fill_queue_rows_effect"
_NODE = "node_floor_fill_queue_rows_effect"
_DSN_ENV = "EXAMPLE_FLOOR_FILL_DSN"
# A marker, not a connection string.
_MARKER = "synthetic-store-marker"
# The wire as a deployed runtime serves it.
_COMMAND = "onex.cmd.omnimarket.floor-fill-queue-rows.v1"
_COMPLETED = "onex.evt.omnimarket.floor-fill-queue-rows-completed.v1"
_FAILED = "onex.evt.omnimarket.floor-fill-queue-rows-failed.v1"


def _handlers(name: str) -> Any:
    return importlib.import_module(f"{_PACKAGE}.handlers.{name}")


class _Runtime:
    """The bus and the runtime behind it: one answer for each command, as ``answer`` names it."""

    def __init__(self, answer: str = "node") -> None:
        self.answer = answer
        self.payloads: list[dict[str, Any]] = []
        self.keys: list[bytes] = []
        self.opened: list[tuple[str, str, Path | None]] = []
        self.late: list[asyncio.Task[None]] = []
        self._subscribers: dict[str, list[Callable[[Any], Awaitable[None]]]] = {}

    async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a caller of this bus joins no consumer group")

    async def subscribe_ungrouped(
        self, topic: str, callback: Callable[[Any], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self._subscribers.setdefault(topic, []).append(callback)

        async def unsubscribe() -> None:
            self._subscribers[topic].remove(callback)
            if not self._subscribers[topic]:
                del self._subscribers[topic]

        return unsubscribe

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        assert topic == _COMMAND
        command = json.loads(value)
        self.payloads.append(command["payload"])
        self.keys.append(key or b"")
        if self.answer == "silent":
            return
        parent: uuid.UUID | None = uuid.UUID(command["envelope_id"])
        correlation = uuid.UUID(command["correlation_id"])
        payload: dict[str, object] = {}
        if self.answer in ("node", "late"):
            model = importlib.import_module("omnimarket.models.floor_fill_queue_rows")
            request = model.ModelFloorFillQueueRowsRequest.model_validate(
                command["payload"]
            )
            node = _handlers("handler_floor_fill_queue_rows")
            result = node.HandlerFloorFillQueueRows().handle(request)
            payload = result.model_dump(mode="json")
        if self.answer in ("crash", "another-command-crash", "another-topic-crash"):
            parent = None
            if self.answer == "another-command-crash":
                correlation = uuid.uuid4()
            origin = "onex.cmd.synthetic.other.v1"
            payload = {
                "correlation_id": str(correlation),
                "status": "failed",
                "failure_class": "RuntimeError",
                "failure_reason": "synthetic handler crash",
                "retryable": True,
                "origin_topic": origin
                if self.answer == "another-topic-crash"
                else _COMMAND,
            }
        reply = ModelEventEnvelope[dict[str, object]](
            payload=payload,
            correlation_id=correlation,
            parent_envelope_id=parent,
            event_type="reply",
        )
        topic_of_reply = _FAILED if payload.get("status") == "failed" else _COMPLETED
        readers = tuple(self._subscribers[topic_of_reply])

        async def deliver(message: SimpleNamespace) -> None:
            for reader in readers:
                await reader(message)

        message = SimpleNamespace(
            value=json.dumps(reply.model_dump(mode="json")).encode()
        )
        if self.answer != "late":
            await deliver(message)
            return

        async def after_the_time_limit() -> None:
            await asyncio.sleep(0.3)
            await deliver(message)

        self.late.append(asyncio.get_running_loop().create_task(after_the_time_limit()))


class _SettingsStore:
    """The settings store both sides read: one current record for each node it holds."""

    def __init__(self) -> None:
        self.records: dict[str, object] = {}

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if overlay_id not in self.records:
            return None
        return {"document": self.records[overlay_id]}


def _overlay(root: Path, node: str, document: object) -> None:
    path = root / node / "overlay.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A host's settings, the runtime's store and the bus between them. Only the runtime holds the store address."""
    root = tmp_path / "roots"
    example = Path(fill.__file__).parents[1] / "node_floor_fill_orchestrator"
    document = yaml.safe_load((example / "overlay.example.yaml").read_text("utf-8"))
    document["floor_fill_live"]["store_dsn_env_file"] = str(tmp_path / "absent.env")
    _overlay(root, "node_floor_fill_orchestrator", document)
    table = {
        "hosts": [{"name": "host-a", "target": "host-a"}],
        "registry_root_candidates": [str(tmp_path)],
    }
    _overlay(root, "lab_hosts", table)
    settings = _SettingsStore()
    settings.records["node_floor_fill_orchestrator"] = document
    settings.records[_NODE] = {"answer_timeout_seconds": 5.0}
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_or_lane_store",
        lambda *_a: (settings, False),
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    monkeypatch.setenv(_DSN_ENV, _MARKER)
    store = InMemoryFloorStateStore()
    runtime = _Runtime()
    built: list[tuple[str, str]] = []

    @contextlib.asynccontextmanager
    async def opened(
        bus: str, lane: str, kafka_bootstrap: None, root: Path | None
    ) -> AsyncIterator[_Runtime]:
        runtime.opened.append((bus, lane, root))
        yield runtime

    def build(live: Any, *, dsn: str) -> InMemoryFloorStateStore:
        built.append((live.store_table_name, dsn))
        return store

    monkeypatch.setattr(bus_opener, "open_lab_run_bus", opened)
    # Absent at the merge base, where the queue load refuses before it could reach the node.
    with contextlib.suppress(ModuleNotFoundError):
        node = _handlers("handler_floor_fill_queue_rows")
        monkeypatch.setattr(node, "build_live_store", build)
    return SimpleNamespace(
        tmp=tmp_path,
        settings=settings,
        store=store,
        runtime=runtime,
        built=built,
    )


def _queue(store: Any) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )


def _line(lane: str) -> str:
    brief = (
        "priority: P0\\nparent: synthetic-parent\\nfix it\\n"
        "Read at: 2026-12-16T03:00:00Z\\nkind: analysis"
    )
    return "\t".join((lane, "OMN-9", "omnimarket", "lab", "-", brief, ""))


def _load(
    tmp: Path,
    lane: str = "q-bus",
    *,
    store: InMemoryFloorStateStore | None = None,
) -> int:
    """``queue-load`` of one line, by a process that declares no store address."""
    source = tmp / "queue.tsv"
    source.write_text(_line(lane) + "\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    fill.add_arguments(sub.add_parser("queue-load"), "queue-load")
    args = parser.parse_args(
        ["queue-load", "--file", str(source), "--registry-root", str(tmp)]
    )
    return fill.run_verb(args, store=store, environ={})


def test_a_line_loaded_with_no_store_address_is_stored_over_the_bus(
    host: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    direct = InMemoryFloorStateStore()
    assert _load(host.tmp, store=direct) == 0
    capsys.readouterr()

    assert _load(host.tmp) == 0

    answer = json.loads(capsys.readouterr().out)
    assert (answer["added"], answer["stored"]) == (1, 1)
    # The node wrote the line a load with the address writes: its class and its parent with it.
    stored = _queue(host.store).document("q-bus")
    assert stored == _queue(direct).document("q-bus")
    assert stored is not None
    assert "parent: synthetic-parent" in stored
    assert _queue(host.store).is_p0("q-bus")
    assert host.built[0] == ("floor_fill_state", _MARKER)
    assert set(host.runtime.opened) == {("kafka", "dev", host.tmp)}
    assert host.runtime._subscribers == {}
    assert all(key == b"" or uuid.UUID(key.decode()) for key in host.runtime.keys)


def test_a_write_on_a_stale_version_is_answered_false_and_writes_nothing(
    host: SimpleNamespace,
) -> None:
    client = _handlers("handler_floor_fill_queue_rows_send")
    sender = client.HandlerFloorFillQueueRowsSend()
    assert sender.compare_and_set("workqueue:index", 0, 1, '["a"]') is True
    assert sender.compare_and_set("workqueue:index", 0, 1, '["b"]') is False
    assert host.store.load("workqueue:index").payload == '["a"]'
    found = sender.load("workqueue:index")
    assert (found.payload, found.version) == ('["a"]', 1)
    absent = sender.load("workqueue:document:absent")
    assert (absent.payload, absent.version) == (None, 0)


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        ("silent", "queue-rows-no-answer: no reply within 0.05s"),
        ("late", "queue-rows-no-answer: no reply within 0.05s"),
        ("another-command-crash", "queue-rows-no-answer: no reply within 0.05s"),
        ("another-topic-crash", "queue-rows-no-answer: no reply within 0.05s"),
        ("crash", "queue-rows-node-failed"),
    ],
)
def test_a_row_with_no_completed_answer_is_never_counted_stored(
    host: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    refusal: str,
) -> None:
    host.settings.records[_NODE] = {"answer_timeout_seconds": 0.05}
    host.runtime.answer = answer

    assert _load(host.tmp) == fill.EXIT_INPUT_UNAVAILABLE

    printed = capsys.readouterr()
    assert printed.out == ""
    assert refusal in printed.err
    if answer != "crash":
        assert "re-send the line" in printed.err
    else:
        assert "synthetic handler crash" in printed.err
    assert host.store.load("workqueue:index").payload is None


def test_the_nodes_refusal_reaches_the_caller_by_name(
    host: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(_DSN_ENV)

    assert _load(host.tmp) == fill.EXIT_INPUT_UNAVAILABLE

    printed = capsys.readouterr()
    assert printed.out == ""
    assert f"store-dsn-unset:{_DSN_ENV}" in printed.err
    assert host.built == []


@pytest.mark.parametrize(
    "failure", [OSError, InfraConnectionError, LabRunBusError], ids=lambda e: e.__name__
)
def test_a_bus_that_cannot_be_reached_says_send_again(
    host: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: type[Exception],
) -> None:
    def unreachable(bus: str, lane: str, kafka_bootstrap: None, root: None) -> Any:
        raise failure("synthetic: no route")

    monkeypatch.setattr(bus_opener, "open_lab_run_bus", unreachable)

    assert _load(host.tmp) == fill.EXIT_INPUT_UNAVAILABLE

    error = capsys.readouterr().err
    assert f"queue-rows-bus-unavailable:{failure.__name__}" in error
    assert "re-send the line" in error


@pytest.mark.parametrize("record", [None, {}, {"answer_timeout_seconds": 0}])
def test_a_host_with_no_time_limit_in_its_settings_sends_nothing(
    host: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    record: dict[str, int] | None,
) -> None:
    if record is None:
        del host.settings.records[_NODE]
    else:
        host.settings.records[_NODE] = record

    assert _load(host.tmp) == fill.EXIT_INPUT_UNAVAILABLE

    assert "queue-rows-settings-unreadable" in capsys.readouterr().err
    assert host.runtime.payloads == []


def test_a_completed_answer_that_is_no_result_is_refused(
    host: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    host.runtime.answer = "junk"

    assert _load(host.tmp) == fill.EXIT_INPUT_UNAVAILABLE

    assert "queue-rows-unreadable-answer" in capsys.readouterr().err


def test_every_other_verb_still_refuses_on_a_host_with_no_store_address(
    host: SimpleNamespace,
) -> None:
    args = argparse.Namespace(verb="queue-retire", registry_root=str(host.tmp))

    with pytest.raises(ValueError, match=f"store-dsn-unset:{_DSN_ENV}"):
        fill.run_verb(args, environ={})

    assert host.runtime.payloads == []


def test_a_row_answered_for_another_key_is_not_taken_for_the_one_asked(
    host: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = importlib.import_module("omnimarket.models.floor_fill_queue_rows")
    client = _handlers("handler_floor_fill_queue_rows_send")

    def other_row(self: object, request: Any) -> Any:
        return model.ModelFloorFillQueueRowsResult(
            request_id=request.request_id,
            rows=(model.ModelQueueRow(key="workqueue:other", payload="x", version=3),),
        )

    monkeypatch.setattr(client.HandlerFloorFillQueueRowsSend, "handle", other_row)

    found = client.HandlerFloorFillQueueRowsSend().load("workqueue:index")

    assert (found.payload, found.version) == (None, 0)


_REQUEST = uuid.UUID("0f4b7f0e-5a0e-4a53-9b53-5d7f6a0b1c2d")


def _failure_reply(**changed: object) -> bytes:
    payload = {
        "correlation_id": str(_REQUEST),
        "status": "failed",
        "failure_class": "RuntimeError",
        "failure_reason": "synthetic handler crash",
        "retryable": True,
        "origin_topic": _COMMAND,
    }
    return json.dumps({"payload": {**payload, **changed}}).encode()


@pytest.mark.parametrize(
    "value",
    [
        b"not json",
        b"\xff",
        b"[]",
        b"{}",
        b'{"payload": {"error_message": "another shape"}}',
        _failure_reply(status="completed"),
        _failure_reply(correlation_id="7c1e9a52-2b7e-4d9b-8a43-0c6f1f2a9b31"),
        _failure_reply(origin_topic="onex.cmd.synthetic.other.v1"),
    ],
)
def test_only_the_runtimes_reply_to_this_command_is_a_crash(value: bytes) -> None:
    client = _handlers("handler_floor_fill_queue_rows_send")
    sender = client.HandlerFloorFillQueueRowsSend

    assert sender._crash_reply(value, _REQUEST, _COMMAND) is None
    assert sender._crash_reply(_failure_reply(), _REQUEST, _COMMAND) is not None
