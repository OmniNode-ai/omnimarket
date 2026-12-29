# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One unit of work runs once on its pool host, however often its command arrives (OMN-28560)."""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_work_unit_effect import (
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import request_digest

from .unit_host_process import HOST, Runner

pytestmark = pytest.mark.unit

_HERE = Path(__file__).parent
_NODES = _HERE.parents[1] / "src" / "omnimarket" / "nodes"
_SHA = "1" * 40
_UNIT = "lw-unit-once-0001"


def _request(**overrides: object) -> ModelLabWorkUnitRequest:
    fields: dict[str, object] = {
        "work_unit_id": _UNIT,
        "target_host": HOST,
        "repo": "OmniNode-ai/omnimarket",
        "commit_sha": _SHA,
        "argv": ["env", "PLANTED=value-kept-off-disk", "uv", "run", "pytest"],
        "need_tools": ["git", "uv"],
        "timeout_seconds": 60,
        "lane": "test-lane",
    }
    fields.update(overrides)
    return ModelLabWorkUnitRequest.model_validate(fields)


def _draft(task: str) -> ModelLabWorkUnitRequest:
    return _request(
        kind="code_draft",
        argv=["onex", "code-edit", "run"],
        code_draft={
            "task": task,
            "writable_globs": ["src/*.py"],
            "checks": [{"name": "c", "argv": ["uv", "run", "pytest"]}],
            "max_turns": 1,
            "backend_id": "backend",
            "max_diff_bytes": 100,
        },
    )


def _command(request: ModelLabWorkUnitRequest) -> ModelEventEnvelope[dict[str, object]]:
    return ModelEventEnvelope[dict[str, object]](
        payload=request.model_dump(mode="json", exclude_none=True),
        correlation_id=uuid.uuid4(),
        event_type=event_type_for(load_lab_work_topics().command),
    )


def _wire(envelope: ModelEventEnvelope[dict[str, object]]) -> bytes:
    return json.dumps(envelope.model_dump(mode="json")).encode("utf-8")


class _Serve:
    """A serve process in this OS process, with everything it published."""

    def __init__(self, root: Path, *, hold: float = 0.0, max_units: int = 1) -> None:
        self.root = root
        self.hold = hold
        self.max_units = max_units
        self.seen: list[tuple[str, dict[str, object]]] = []

    async def __aenter__(self) -> _Serve:
        self.topics = load_lab_work_topics()
        self.bus = EventBusInmemory(environment="local", group="unit-once")
        await self.bus.start()
        for name in ("success", "failure", "taken"):
            # The taken topic is absent before OMN-28431; the run counts still judge.
            if topic := getattr(self.topics, name, None):
                await self.bus.subscribe_ungrouped(topic, self._record(name))
        self.host = LabWorkHost(
            self.bus,
            HandlerLabWorkUnitEffect(HOST, Runner(self.root, self.hold)),
            HandlerHostCapacityAdvertiseEffect(),
            max_units=self.max_units,
        )
        await self.host.start(advertise=False)
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.host.stop()
        await self.bus.close()

    def _record(self, name: str) -> object:
        async def on_message(message: object) -> None:
            self.seen.append((name, json.loads(message.value)))

        return on_message

    async def send(self, *envelopes: ModelEventEnvelope[dict[str, object]]) -> None:
        for envelope in envelopes:
            await self.bus.publish(self.topics.command, b"k", _wire(envelope))
        await asyncio.sleep(0.05)
        await self.host.drain()

    def results(self) -> list[tuple[str, str]]:
        return [
            (name, str(raw.get("parent_envelope_id")))
            for name, raw in self.seen
            if name != "taken"
        ]

    def answers(self) -> list[str]:
        return [
            str(raw["payload"]["answer"])
            for name, raw in self.seen
            if name == "taken" and raw["payload"].get("answer")
        ]


def _fail_after_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker starts, then fails with a text that quotes its command."""
    run = Runner.run

    def run_then_fail(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        run(self, request, host_name)
        raise RuntimeError(f"worker lost: {request.argv}")

    monkeypatch.setattr(Runner, "run", run_then_fail)


def _starts(root: Path) -> list[str]:
    path = root / "starts"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _claims(root: Path) -> list[Path]:
    return sorted((root / "claims" / HOST).glob("*.json"))


def _spawn(root: Path, command: Path, go: Path, hold: float) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.lab_work.unit_host_process",
            str(root),
            str(command),
            str(go),
            str(hold),
        ],
        cwd=_HERE.parents[1],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    return process


# AC1


def test_host_claims_once_across_two_processes(tmp_path: Path) -> None:
    for attempt in range(3):
        root, go = tmp_path / str(attempt), tmp_path / f"go-{attempt}"
        command = tmp_path / f"command-{attempt}"
        command.write_bytes(_wire(_command(_request())))
        processes = [_spawn(root, command, go, 0.3) for _ in range(2)]
        go.touch()
        assert [p.wait(timeout=60) for p in processes] == [0, 0]
        assert _starts(root) == [_UNIT]
        assert len(_claims(root)) == 1


def test_host_claims_once_when_the_second_process_looks_before_the_first_writes(
    tmp_path: Path,
) -> None:
    """The order is forced by two FIFOs: nothing here waits for a time."""
    root, go, hold = tmp_path / "claims", tmp_path / "go", tmp_path / "hold"
    os.mkfifo(go)
    os.mkfifo(hold)

    def spawn(command_id: str, *fifos: str) -> subprocess.Popen[str]:
        module = "tests.lab_work.claim_barrier_process"
        argv = [sys.executable, "-m", module, str(root), command_id, *fifos]
        return subprocess.Popen(
            argv, cwd=_HERE.parents[1], stdout=subprocess.PIPE, text=True
        )

    def line(process: subprocess.Popen[str]) -> str:
        assert process.stdout is not None
        return process.stdout.readline().strip()

    processes = [spawn("first", str(go), str(hold))]
    # Only a hang ends here: the order never depends on this limit.
    watchdog = threading.Timer(120, lambda: [p.kill() for p in processes])
    watchdog.start()
    try:
        assert line(processes[0]) == "looked"
        processes.append(spawn("second", "-", "-"))
        second = line(processes[1])
        if second != "blocked":
            # It did not wait: it ends, and drops its claim, before the first writes.
            processes[1].wait()
        go.write_bytes(b"go")
        first = line(processes[0])
        if second == "blocked":
            second = line(processes[1])
        hold.write_bytes(b"end")
        assert [p.wait() for p in processes] == [0, 0]
    finally:
        watchdog.cancel()
        for process in processes:
            process.kill()
    assert [first, second] == ["answer new", "answer same"]


def test_host_claims_once_across_two_workers_and_a_restart(tmp_path: Path) -> None:
    async def scenario() -> None:
        first = _command(_request())
        async with _Serve(tmp_path, hold=0.2, max_units=2) as serve:
            await serve.send(first, first)
        async with _Serve(tmp_path) as serve:
            await serve.send(first)

    asyncio.run(scenario())
    assert _starts(tmp_path) == [_UNIT]


def test_host_claims_once_and_flushes_before_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    flush = os.fsync

    def recording_flush(descriptor: int) -> None:
        kind = "folder" if os.path.isdir(f"/proc/self/fd/{descriptor}") else "file"
        order.append(f"flush-{kind}")
        flush(descriptor)

    monkeypatch.setattr(os, "fsync", recording_flush)

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            publish = serve.bus.publish

            async def recording_publish(topic: str, *args: object) -> None:
                if topic == getattr(serve.topics, "taken", None):
                    order.append("taken" if _claims(tmp_path) else "taken-unclaimed")
                await publish(topic, *args)

            monkeypatch.setattr(serve.bus, "publish", recording_publish)
            await serve.send(_command(_request()))

    asyncio.run(scenario())
    assert "taken" in order, order
    before = order[: order.index("taken")]
    assert "flush-file" in before
    assert before[-1] == "flush-folder"


@pytest.mark.parametrize("broken", ["unwritable", "unflushed", "unreadable"])
def test_host_claims_once_and_runs_nothing_without_a_claim(
    broken: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims = tmp_path / "claims" / HOST
    if broken == "unwritable":
        claims.parent.mkdir()
        claims.write_text("a file, not a folder", encoding="utf-8")
    elif broken == "unreadable":
        claims.mkdir(parents=True)
        (claims / f"{_UNIT}.json").write_text("not a record", encoding="utf-8")
    else:

        def refuse(descriptor: int) -> None:
            raise OSError("no flush")

        monkeypatch.setattr(os, "fsync", refuse)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))
        return serve

    serve = asyncio.run(scenario())
    assert _starts(tmp_path) == []
    assert serve.seen == []


def test_host_claims_once_and_an_empty_claim_file_is_no_free_unit(
    tmp_path: Path,
) -> None:
    claims = tmp_path / "claims" / HOST
    claims.mkdir(parents=True)
    (claims / f"{_UNIT}.json").write_text("", encoding="utf-8")

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))

    asyncio.run(scenario())
    assert _starts(tmp_path) == []


def test_host_claims_once_also_when_the_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_after_start(monkeypatch)
    command = _command(_request())

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(command, _command(_request()))
        async with _Serve(tmp_path) as serve:
            await serve.send(command)

    asyncio.run(scenario())
    assert _starts(tmp_path) == [_UNIT]
    assert len(_claims(tmp_path)) == 1


def test_host_claims_once_through_the_claim_operation(tmp_path: Path) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import HandlerUnitClaim
    from omnimarket.nodes.node_lab_work_unit_effect.models.model_unit_claim import (
        ModelUnitClaimRequest,
    )

    handler = HandlerUnitClaim()
    request = ModelUnitClaimRequest(
        claim_root=str(tmp_path), work_unit_id=_UNIT, digest="d", command_id="c"
    )
    assert handler.handle(request).answer == "new"
    assert handler.handle(request).answer == "same"


def test_host_claims_once_and_flushes_each_new_folder_into_its_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The calls and their order are asserted; no power loss is staged here."""
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    events: list[str] = []
    mkdir, flush = Path.mkdir, os.fsync

    def recording_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        events.append(f"mkdir {self}")
        mkdir(self, *args, **kwargs)

    def recording_flush(descriptor: int) -> None:
        events.append(f"flush {os.readlink(f'/proc/self/fd/{descriptor}')}")
        flush(descriptor)

    monkeypatch.setattr(Path, "mkdir", recording_mkdir)
    monkeypatch.setattr(os, "fsync", recording_flush)
    root = tmp_path / "a" / "b"

    FileUnitClaims(root).claim(_UNIT, "digest", "command")

    assert events[:4] == [
        f"mkdir {tmp_path / 'a'}",
        f"flush {tmp_path}",
        f"mkdir {root}",
        f"flush {tmp_path / 'a'}",
    ]


# AC2


class _ProgramError(Exception):
    pass


@pytest.mark.parametrize(
    "error", [RuntimeError, ValueError, OSError, KeyError, _ProgramError]
)
def test_other_request_is_refused_and_no_exception_text_is_kept(
    error: type[Exception], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Runner, request: ModelLabWorkUnitRequest, host_name: str) -> object:
        raise error(f"lost: {request.argv}")

    monkeypatch.setattr(Runner, "run", fail)
    request = _request(argv=_MARKED_ARGV)

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(request))

    asyncio.run(scenario())
    _assert_nothing_kept(tmp_path, request)


def test_other_request_is_refused_and_no_file_keeps_the_request_from_an_exception_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Runner, request: ModelLabWorkUnitRequest, host_name: str) -> object:
        raise RuntimeError(f"lost: {request.argv}")

    monkeypatch.setattr(Runner, "run", fail)
    request = _request(argv=["uv", "run", "zq-one", "--zq=two"])

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(request))
            assert serve.results()

    asyncio.run(scenario())
    _assert_nothing_kept(tmp_path, request)


@pytest.mark.parametrize("case", ["exception", "detail", "unreadable"])
def test_other_request_is_refused_and_no_written_text_holds_an_environment_value(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = Runner.run

    def fail_or_describe(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        if case == "exception":
            raise ValueError(f"lost: {request.argv}")
        return receipt.model_copy(update={"detail": f"lost: {request.argv}"})

    monkeypatch.setattr(Runner, "run", fail_or_describe)
    command = _command(_request(argv=_MARKED_ARGV))
    if case == "unreadable":
        payload = {**command.payload, "argv": [f"PLANTED={_MARKED_VALUE}", ""]}
        command = command.model_copy(update={"payload": payload})

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(command)
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    assert serve.results(), serve.seen
    assert _MARKED_VALUE not in json.dumps(serve.seen)
    assert _MARKED_VALUE not in caplog.text


@pytest.mark.parametrize("status", ["infra_error", "refused", "timed_out", "completed"])
def test_other_request_is_refused_and_no_receipt_detail_is_kept(
    status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Runner.run

    def run_with_detail(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(
            update={"status": status, "detail": f"zq-program-text {request.argv}"}
        )

    monkeypatch.setattr(Runner, "run", run_with_detail)
    request = _request(argv=_MARKED_ARGV)

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(request))

    asyncio.run(scenario())
    _assert_nothing_kept(tmp_path, request)
    (record,) = _claims(tmp_path)
    stored = record.read_text(encoding="utf-8")
    assert "zq-program-text" not in stored
    assert "detail not kept on disk" in stored


@pytest.mark.parametrize(
    ("first", "other"),
    [
        (
            _request(argv=["uv", "run", "pytest", "-q"]),
            _request(argv=["uv", "run", "-q", "pytest"]),
        ),
        (_request(), _request(need_tools=["git"])),
        (_draft("one task"), _draft("another task")),
        (_request(), _request(commit_sha="2" * 40)),
        (_request(), _request(timeout_seconds=61)),
        (
            _request(argv=["env", "PLANTED=one", "uv", "run", "pytest"]),
            _request(argv=["env", "PLANTED=two", "uv", "run", "pytest"]),
        ),
        (_request(), _request(repo="OmniNode-ai/omnibase_core")),
        (_request(), _request(lane="other-lane")),
        (_request(), _request(kind="lint")),
    ],
    ids=[
        "argument-order",
        "tools",
        "draft",
        "revision",
        "time-limit",
        "environment-value",
        "repository",
        "lane",
        "kind",
    ],
)
def test_other_request_is_refused_by_name_also_after_a_restart(
    first: ModelLabWorkUnitRequest, other: ModelLabWorkUnitRequest, tmp_path: Path
) -> None:
    async def scenario() -> list[_Serve]:
        async with _Serve(tmp_path) as before:
            await before.send(_command(first), _command(other))
        async with _Serve(tmp_path) as after:
            await after.send(_command(other))
        return [before, after]

    before, after = asyncio.run(scenario())
    assert _starts(tmp_path) == [_UNIT]
    assert before.answers() == ["other_request"]
    assert after.answers() == ["other_request"]
    assert after.results() == []


def test_other_request_is_refused_and_only_the_digest_is_kept(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))

    asyncio.run(scenario())
    (record,) = _claims(tmp_path)
    stored = record.read_text(encoding="utf-8")
    assert set(json.loads(stored)) == {
        "work_unit_id",
        "digest",
        "command_id",
        "state",
        "outcome",
        "result",
    }
    assert "value-kept-off-disk" not in stored
    assert "pytest" not in stored


def test_other_request_is_refused_and_a_failed_run_keeps_no_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_after_start(monkeypatch)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))
        return serve

    serve = asyncio.run(scenario())
    assert [name for name, _ in serve.results()] == ["failure"]
    (record,) = _claims(tmp_path)
    stored = record.read_text(encoding="utf-8")
    assert json.loads(stored)["outcome"] == "failure"
    assert "value-kept-off-disk" not in stored
    assert "pytest" not in stored


_MARKED_VALUE = "zq-marked-env-value"
_MARKED_ARGV = ["env", f"PLANTED={_MARKED_VALUE}", "uv", "run", "zq-one", "--zq=two"]
#: A tool the host's handler refuses, so the refusal has a word of the request to quote.
_REFUSED_ARGV = ["env", f"PLANTED={_MARKED_VALUE}", "zq-tool", "zq-one"]


def _assert_nothing_kept(root: Path, *requests: ModelLabWorkUnitRequest) -> None:
    """No file under ``root``, hidden and temporary ones too, holds any of a request."""
    needles = {"PLANTED", _MARKED_VALUE}
    for request in requests:
        needles.update(word for word in request.argv if "zq" in word)
        needles.update({json.dumps(request.argv), request.model_dump_json()})
    files = [path for path in root.rglob("*") if path.is_file()]
    assert [path for path in files if path.suffix == ".json"], files
    for path in files:
        stored = path.read_bytes()
        assert [n for n in needles if n.encode() in stored] == [], path


@pytest.mark.parametrize("case", ["success", "failure", "refusal"])
def test_other_request_is_refused_and_no_file_keeps_the_request(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case == "failure":
        _fail_after_start(monkeypatch)
    argv = _REFUSED_ARGV if case == "refusal" else _MARKED_ARGV
    first = _request(argv=argv)
    other = _request(argv=[*argv, "zq-added"])

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(first), _command(other))
            _assert_nothing_kept(tmp_path, first, other)
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(first), _command(other))

    asyncio.run(scenario())
    _assert_nothing_kept(tmp_path, first, other)
    assert _starts(tmp_path) == ([] if case == "refusal" else [_UNIT])


def test_other_request_is_refused_and_a_killed_run_keeps_no_request(
    tmp_path: Path,
) -> None:
    request = _request(argv=_MARKED_ARGV)
    command = _command(request)
    (tmp_path / "command").write_bytes(_wire(command))
    root, go = tmp_path / "root", tmp_path / "go"
    process = _spawn(root, tmp_path / "command", go, 60)
    go.touch()
    deadline = time.monotonic() + 30
    while _starts(root) != [_UNIT]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=30)
    _assert_nothing_kept(root, request)

    async def scenario() -> None:
        async with _Serve(root) as serve:
            await serve.send(command)

    asyncio.run(scenario())
    _assert_nothing_kept(root, request)


def test_other_request_is_refused_and_only_a_printed_value_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The named exception: what the program prints is stored for the second caller."""
    run = Runner.run

    def run_and_print(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(update={"output_tail": f"said {_MARKED_VALUE}"})

    monkeypatch.setattr(Runner, "run", run_and_print)
    request = _request(argv=_MARKED_ARGV)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(request))
        async with _Serve(tmp_path) as later:
            await later.send(_command(request))
        return later

    later = asyncio.run(scenario())
    ((_, replayed),) = [(n, raw) for n, raw in later.seen if n == "success"]
    assert replayed["payload"]["output_tail"] == f"said {_MARKED_VALUE}"
    (record,) = _claims(tmp_path)
    stored = json.loads(record.read_text(encoding="utf-8"))
    assert stored["result"].pop("output_tail") == f"said {_MARKED_VALUE}"
    assert _MARKED_VALUE not in json.dumps(stored)


def test_other_request_is_refused_by_the_placer_within_one_process() -> None:
    from omnimarket.models.model_lab_fill_fire_headroom import (
        ModelLabFillDecidedRecord,
    )
    from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_fire_headroom import (
        HandlerLabFillFireHeadroom,
    )

    def plan(host: str, *argv: str) -> ModelLabFillDecidedRecord:
        work = {"repo": "owner/name", "commit_sha": _SHA, "argv": list(argv)}
        item = {
            "lane": "lab-fill-omn1-0101",
            "ticket": "OMN-1",
            "host": host,
            "work_unit": {**work, "timeout_seconds": 600},
        }
        return ModelLabFillDecidedRecord.model_validate({"dispatch": [item]})

    placer, table = HandlerLabFillFireHeadroom(), _Table()

    def deliver(decided: ModelLabFillDecidedRecord) -> list[object]:
        return [
            command
            for event in placer.handle(decided).events
            for command in table.apply(event.payload.model_dump(mode="json"))
        ]

    assert len(deliver(plan("host-a", "uv", "run", "pytest"))) == 1
    assert deliver(plan("host-b", "uv", "run", "pytest")) == []
    assert deliver(plan("host-a", "uv", "run", "pytest", "-x")) == []
    (unit,) = table.rows
    assert str(table.row(unit)["detail"]).startswith("refused:")


# AC3


def test_first_caller_gets_its_result_despite_duplicates_and_conflicts(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[_Serve, str, str]:
        first, second = _command(_request()), _command(_request())
        conflict = _command(_request(timeout_seconds=61))
        async with _Serve(tmp_path, hold=0.4, max_units=4) as serve:
            # The first command holds the claim before any other arrives.
            await serve.bus.publish(serve.topics.command, b"k", _wire(first))
            while not _starts(tmp_path):
                await asyncio.sleep(0.01)
            await serve.send(first, second, conflict)
            await serve.send(second)
        return serve, str(first.envelope_id), str(second.envelope_id)

    serve, first, second = asyncio.run(scenario())
    assert _starts(tmp_path) == [_UNIT]
    assert serve.results() == [("success", first), ("success", second)]
    assert sorted(serve.answers()) == ["other_request", "pending"]
    by_parent = {
        str(raw["parent_envelope_id"]): raw["payload"]
        for name, raw in serve.seen
        if name == "success"
    }
    # The stored copy keeps every field of the first run but its free text.
    kept = {k: v for k, v in by_parent[second].items() if k != "detail"}
    assert kept == {k: v for k, v in by_parent[first].items() if k != "detail"}
    assert by_parent[second]["detail"].startswith(("detail not kept", "file-entry"))
    assert kept["work_unit_id"] == _UNIT
    assert by_parent[first]["output_tail"] == "real result"


def test_first_caller_gets_its_result_and_a_second_caller_a_named_answer(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[object, object]:
        async with _Serve(tmp_path, hold=0.5, max_units=2) as serve:
            callers = [LabWorkCaller(serve.bus, wait_slack_seconds=1) for _ in range(2)]
            for caller in callers:
                await caller.start()
            first = asyncio.create_task(callers[0].dispatch(_request()))
            while not _starts(tmp_path):
                await asyncio.sleep(0.01)
            second = await asyncio.wait_for(callers[1].dispatch(_request()), 5)
            result = await first
            for caller in callers:
                await caller.stop()
        return result, second

    first, second = asyncio.run(scenario())
    assert first.output_tail == "real result"
    assert "pool host answer pending" in second.detail


def test_first_caller_gets_its_result_despite_an_unreadable_copy_of_its_command(
    tmp_path: Path,
) -> None:
    first = _command(_request())
    broken = first.model_copy(
        update={"payload": {"target_host": HOST, "work_unit_id": _UNIT}}
    )

    async def scenario() -> _Serve:
        async with _Serve(tmp_path, hold=0.4, max_units=2) as serve:
            await serve.bus.publish(serve.topics.command, b"k", _wire(first))
            while not _starts(tmp_path):
                await asyncio.sleep(0.01)
            await serve.send(broken)
            await serve.send(broken)
        async with _Serve(tmp_path) as later:
            await later.send(broken)
        serve.seen += later.seen
        return serve

    serve = asyncio.run(scenario())
    assert serve.results() == [("success", str(first.envelope_id))]


def test_first_caller_gets_its_result_but_an_unbound_unreadable_command_fails(
    tmp_path: Path,
) -> None:
    broken = _command(_request()).model_copy(update={"payload": {"target_host": HOST}})

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(broken)
        return serve

    serve = asyncio.run(scenario())
    assert serve.results() == [("failure", str(broken.envelope_id))]


def test_first_caller_gets_its_result_and_no_failure_for_a_changed_redelivery(
    tmp_path: Path,
) -> None:
    first = _command(_request())
    changed = first.model_copy(
        update={
            "payload": _request(timeout_seconds=61).model_dump(
                mode="json", exclude_none=True
            )
        }
    )

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(first, changed)
        return serve

    serve = asyncio.run(scenario())
    assert serve.results() == [("success", str(first.envelope_id))]


def test_first_caller_gets_its_result_or_none_when_the_claim_cannot_be_read(
    tmp_path: Path,
) -> None:
    claims = tmp_path / "claims" / HOST
    claims.mkdir(parents=True)
    (claims / f"{_UNIT}.json").write_text("not a record", encoding="utf-8")

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))
        return serve

    serve = asyncio.run(scenario())
    assert serve.results() == []
    assert serve.answers() == []


def test_first_caller_gets_its_result_or_its_wait_goes_on_when_it_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    def refuse(*_: object) -> None:
        raise OSError("not stored")

    monkeypatch.setattr(FileUnitClaims, "finish", refuse)

    async def scenario() -> tuple[_Serve, object]:
        async with _Serve(tmp_path) as serve:
            caller = LabWorkCaller(serve.bus, wait_slack_seconds=1)
            await caller.start()
            receipt = await caller.dispatch(_request(timeout_seconds=1))
            await caller.stop()
        return serve, receipt

    serve, receipt = asyncio.run(scenario())
    assert serve.answers() == ["outcome_unknown"]
    assert "no terminal for unit" in receipt.detail


def test_first_caller_gets_its_result_and_a_stored_failure_stays_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_after_start(monkeypatch)
    command = _command(_request())

    async def scenario() -> list[_Serve]:
        async with _Serve(tmp_path) as before:
            await before.send(command, _command(_request()))
        async with _Serve(tmp_path) as after:
            await after.send(command)
        return [before, after]

    before, after = asyncio.run(scenario())
    assert [name for name, _ in before.results()] == ["failure", "failure"]
    assert [name for name, _ in after.results()] == ["failure"]


def test_first_caller_gets_its_result_or_a_pending_answer_when_it_is_abandoned(
    tmp_path: Path,
) -> None:
    """A unit whose process died answers a new caller by name, within its wait."""
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    abandoned = FileUnitClaims(tmp_path / "claims" / HOST)
    abandoned.claim(_UNIT, request_digest(_request()), "another-command")
    for descriptor in abandoned._locks.values():
        os.close(descriptor)

    async def scenario() -> object:
        async with _Serve(tmp_path) as serve:
            caller = LabWorkCaller(serve.bus, wait_slack_seconds=1)
            await caller.start()
            answer = await asyncio.wait_for(caller.dispatch(_request()), 20)
            await caller.stop()
        return answer

    answer = asyncio.run(scenario())
    assert "pool host answer pending" in answer.detail
    assert _starts(tmp_path) == []


# AC4


class _Table:
    """The runtime's side of state_io: versioned rows and a compare-and-set write."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, int]] = {}

    def apply(self, event: Mapping[str, object]) -> list[object]:
        """One delivery: the unit commands it ends up sending."""
        from omnibase_infra.runtime.state_io.state_store_adapter import (
            CONTEXTVAR_STATE_IO_ROWS,
        )

        from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_unit_start import (
            HandlerLabFillUnitStart,
        )
        from omnimarket.nodes.node_lab_fill_unit_reducer.handlers.handler_lab_fill_unit_reducer import (
            HandlerLabFillUnitReducer,
            ModelLabFillUnitEvent,
        )
        from omnimarket.nodes.node_lab_fill_unit_reducer.state_codec import StateIoCodec

        folded = ModelLabFillUnitEvent.model_validate(dict(event))
        key = folded.plan_unit_key
        payload, version = self.rows.get(key, (None, -1))
        bound = CONTEXTVAR_STATE_IO_ROWS.set({key: (payload, version)})
        try:
            state = HandlerLabFillUnitReducer().handle(folded)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(bound)
        staged = StateIoCodec().flush(key)
        if staged is not None:
            self.rows[key] = (staged, version + 1)
        if state is None:
            return []
        return [
            sent.payload
            for sent in HandlerLabFillUnitStart().handle(state).events
            if isinstance(sent.payload, ModelLabWorkUnitRequest)
        ]

    def row(self, key: object) -> dict[str, object]:
        row: dict[str, object] = json.loads(self.rows[str(key)][0])
        return row


def _place(host: str, **unit: object) -> dict[str, object]:
    """The planned event a placer process of its own emits for one host."""
    declared = {
        "repo": "owner/name",
        "commit_sha": _SHA,
        "argv": ["uv", "run", "pytest"],
        "timeout_seconds": 600,
        **unit,
    }
    item = {
        "lane": "lab-fill-omn1-0101",
        "ticket": "OMN-1",
        "host": host,
        "work_unit": declared,
    }
    done = subprocess.run(
        [sys.executable, "-m", "tests.lab_work.placer_process", json.dumps(item)],
        cwd=_HERE.parents[1],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    event: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    return event


def test_first_assignment_is_kept_against_a_second_placer_and_a_replay() -> None:
    first, second = _place("host-a"), _place("host-b")
    table = _Table()

    sent = [c for event in (first, first, second, first) for c in table.apply(event)]

    assert [c.target_host for c in sent] == ["host-a"]
    assert first["work_unit_id"] == second["work_unit_id"]
    row = table.row(first["work_unit_id"])
    assert row["host"] == "host-a"
    assert len(str(row["request_digest"])) == 64
    assert row["detail"] == ""


def test_first_assignment_is_kept_when_a_later_plan_changes_the_request() -> None:
    first = _place("host-a")
    changed = _place("host-b", argv=["uv", "run", "pytest", "-x"])
    table = _Table()

    sent = [c for event in (first, changed) for c in table.apply(event)]

    assert [c.argv for c in sent] == [["uv", "run", "pytest"]]
    row = table.row(first["work_unit_id"])
    assert row["host"] == "host-a"
    assert str(row["detail"]).startswith("refused:")


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "completed", "exit_code": 0, "host": "host-b"},
        {"error_message": "it failed", "host": "host-b"},
        {"status": "completed", "exit_code": 0},
        {
            "status": "completed",
            "exit_code": 0,
            "host": "host-a",
            "commit_sha": "2" * 40,
        },
        {"taken_by": "host-b"},
        {"taken_by": "host-a", "answer": "other_request"},
        {"taken_by": "host-a", "answer": "other_request", "request_digest": "0" * 64},
        {"taken_by": "host-a", "answer": "pending", "request_digest": "0" * 64},
        {"taken_by": "host-a", "request_digest": "0" * 64},
    ],
)
def test_first_assignment_is_kept_and_only_its_host_and_request_move_it(
    answer: dict[str, object],
) -> None:
    planned = _place("host-a")
    unit = planned["work_unit_id"]
    table = _Table()
    table.apply(planned)

    table.apply({"work_unit_id": unit, **answer})

    assert table.row(unit)["state"] == "sent"


def test_first_assignment_is_kept_and_its_hosts_refusal_of_it_is_recorded() -> None:
    planned = _place("host-a")
    unit = planned["work_unit_id"]
    table = _Table()
    table.apply(planned)
    digest = table.row(unit)["request_digest"]

    table.apply(
        {
            "work_unit_id": unit,
            "taken_by": "host-a",
            "answer": "other_request",
            "request_digest": digest,
        }
    )
    table.apply({"work_unit_id": unit, "host": "host-a", "status": "completed"})

    assert table.row(unit)["state"] == "refused"


def test_first_assignment_is_kept_through_the_answers_of_a_real_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identity_written(monkeypatch)
    planned = _place(HOST, repo="OmniNode-ai/omnimarket")
    table = _Table()
    (command,) = table.apply(planned)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(command))
        return serve

    serve = asyncio.run(scenario())
    for _, raw in serve.seen:
        table.apply(raw["payload"])

    assert [name for name, _ in serve.seen] == ["taken", "success"]
    assert table.row(planned["work_unit_id"])["state"] == "failed"


@pytest.mark.parametrize(
    "end",
    [
        [{"tick_now": 100, "limit_seconds": 1}, {"tick_now": 200, "limit_seconds": 1}],
        [{"host": "host-a", "status": "completed", "exit_code": 0}],
        [{"host": "host-a", "error_message": "it failed"}],
        [{"host": "host-a", "status": "refused"}],
        [{"taken_by": "host-a"}, {"taken_by": "host-a", "answer": "outcome_unknown"}],
    ],
    ids=["not_taken", "finished", "failed", "refused", "outcome_unknown"],
)
def test_first_assignment_is_kept_and_an_ended_unit_is_never_sent_again(
    end: list[dict[str, object]],
) -> None:
    first, moved = _place("host-a"), _place("host-b")
    unit = first["work_unit_id"]
    table = _Table()
    table.apply(first)
    for event in end:
        if "taken_by" in event and "answer" in event:
            event = {**event, "request_digest": table.row(unit)["request_digest"]}
        elif "host" in event:
            event = {**_own(table.row(unit)), **event}
        table.apply({"work_unit_id": unit, **event})
    state = table.row(unit)["state"]
    assert state != "sent"

    assert table.apply(first) == []
    assert table.apply(moved) == []
    assert table.row(unit)["state"] == state
    assert table.row(unit)["host"] == "host-a"


# AC5


def test_unknown_outcome_is_kept_after_a_killed_run_and_closed_later(
    tmp_path: Path,
) -> None:
    command = _command(_request())
    (tmp_path / "command").write_bytes(_wire(command))
    root, go = tmp_path / "root", tmp_path / "go"
    process = _spawn(root, tmp_path / "command", go, 60)
    go.touch()
    deadline = time.monotonic() + 30
    while _starts(root) != [_UNIT]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=30)

    async def scenario() -> _Serve:
        async with _Serve(root) as serve:
            await serve.send(command, _command(_request()))
        return serve

    serve = asyncio.run(scenario())
    assert _starts(root) == [_UNIT]
    assert serve.results() == []
    assert serve.answers() == ["outcome_unknown", "outcome_unknown", "pending"]
    (record,) = _claims(root)
    assert json.loads(record.read_text(encoding="utf-8"))["state"] == "outcome_unknown"

    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    FileUnitClaims(record.parent).finish(_UNIT, "failure", {"error_message": "late"})
    closed = json.loads(record.read_text(encoding="utf-8"))
    assert (closed["state"], closed["outcome"]) == ("done", "failure")


@pytest.mark.parametrize("broken", ["file", "folder"])
def test_unknown_outcome_is_kept_when_the_result_cannot_be_stored(
    broken: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing: list[bool] = []
    flush = os.fsync
    run = Runner.run

    def flush_or_refuse(descriptor: int) -> None:
        folder = os.path.isdir(f"/proc/self/fd/{descriptor}")
        if refusing and folder == (broken == "folder"):
            raise OSError("no flush")
        flush(descriptor)

    def run_then_refuse(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        refusing.append(True)
        return receipt

    monkeypatch.setattr(os, "fsync", flush_or_refuse)
    monkeypatch.setattr(Runner, "run", run_then_refuse)
    command = _command(_request())

    async def scenario() -> list[_Serve]:
        async with _Serve(tmp_path) as before:
            await before.send(command)
        refusing.clear()
        async with _Serve(tmp_path) as after:
            await after.send(command)
        return [before, after]

    before, after = asyncio.run(scenario())
    assert _starts(tmp_path) == [_UNIT]
    assert before.results() == []
    assert after.results() == []
    assert before.answers() == ["outcome_unknown"]
    assert set(after.answers()) == {"outcome_unknown"}


@pytest.mark.parametrize(
    ("late", "state"),
    [
        ({"status": "completed", "exit_code": 0}, "finished"),
        ({"error_message": "it failed"}, "failed"),
    ],
)
def test_unknown_outcome_is_kept_on_the_placed_row_until_a_result(
    late: dict[str, object], state: str
) -> None:
    planned = _place("host-a")
    unit = planned["work_unit_id"]
    table = _Table()
    table.apply(planned)

    digest = table.row(unit)["request_digest"]
    heard = {"work_unit_id": unit, "taken_by": "host-a", "request_digest": digest}
    table.apply({**heard, "answer": ""})
    table.apply({**heard, "answer": "outcome_unknown"})
    assert table.row(unit)["state"] == "outcome_unknown"
    table.apply({**heard, "answer": "pending"})
    assert table.row(unit)["state"] == "outcome_unknown"
    assert table.apply(planned) == []
    table.apply({**_own(table.row(unit)), "exit_code": None, **late})
    assert table.row(unit)["state"] == state


def test_unknown_outcome_is_kept_for_every_abandoned_claim_after_a_restart(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    units = [f"lw-unit-abandoned-{n}" for n in range(3)]
    abandoned = FileUnitClaims(tmp_path / "claims" / HOST)
    for unit in units:
        abandoned.claim(unit, "digest", f"command-{unit}")
    for descriptor in abandoned._locks.values():
        os.close(descriptor)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await asyncio.sleep(0.05)
        return serve

    serve = asyncio.run(scenario())
    states = [
        json.loads(path.read_text(encoding="utf-8"))["state"]
        for path in _claims(tmp_path)
    ]
    assert states == ["outcome_unknown"] * 3
    said = [
        raw["payload"]["work_unit_id"]
        for name, raw in serve.seen
        if name == "taken" and raw["payload"].get("answer") == "outcome_unknown"
    ]
    assert said == units


def test_host_claims_once_and_a_claim_is_removed_only_past_a_stored_retention(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim

    claims = handler_unit_claim.FileUnitClaims(tmp_path)
    claims.claim(_UNIT, "digest", "command")
    claims.finish(_UNIT, "success", {})
    os.utime(tmp_path / f"{_UNIT}.json", (0, 0))

    # A claim without a result is never removed, however old: its unit must not run again.
    claims.claim("lw-unit-no-result", "digest", "another")
    for descriptor in claims._locks.values():
        os.close(descriptor)
    claims._locks.clear()
    claims.mark_abandoned()
    os.utime(tmp_path / "lw-unit-no-result.json", (0, 0))

    assert handler_unit_claim.claim_retention_seconds(900) is None
    assert claims.purge(int(datetime.now(UTC).timestamp()) * 2) == 0
    assert claims.purge(1000) == 1
    assert claims.claim(_UNIT, "digest", "command").answer == "new"


@pytest.mark.parametrize("stored", [901, 900 + 604800])
def test_claim_retention_must_exceed_age_plus_topic_retention(
    stored: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim

    record = SimpleNamespace(
        retention_seconds=stored, command_topic_retention_seconds=604800
    )
    monkeypatch.setattr(handler_unit_claim, "load_store_setting", lambda *_: record)

    with pytest.raises(
        ValueError, match=r"lab_work_claim_retention\.retention_seconds"
    ):
        handler_unit_claim.claim_retention_seconds(900)


# AC10


def test_unit_records_are_declared_once_and_name_a_model_that_loads() -> None:
    contract = yaml.safe_load(
        (_NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text()
    )
    declared: dict[str, list[Mapping[str, object]]] = {}
    for entry in contract["settable_settings"]:
        declared.setdefault(entry["overlay_id"], []).append(entry)

    for overlay_id in (
        "lab_work_claim_retention",
        "lab_work_result_identity",
        "node_lab_fill_orchestrator",
        "node_function_generation_orchestrator",
        "node_function_generation_test_effect",
        "node_function_generation_open_run_read_effect",
    ):
        (entry,) = declared[overlay_id]
        assert entry["whole_document"] is True
        assert entry["first_document"] == {}
        module, _, name = str(entry["document_model"]).partition(":")
        assert issubclass(getattr(importlib.import_module(module), name), BaseModel)


# AC6


def _sends(contract: dict[str, object], topic: str) -> bool:
    """A sender declares the topic as published or holds WRITE on it; a reader does neither."""
    bus = contract.get("event_bus") or {}
    grants = contract.get("broker_acl_grants") or []
    assert isinstance(bus, dict)
    assert isinstance(grants, list)
    return topic in (bus.get("publish_topics") or []) or any(
        grant["name"] == topic and grant["operation"] == "WRITE"
        for principal in grants
        for grant in principal["grants"]
    )


def test_senders_are_named_without_the_readers_of_the_command() -> None:
    topic = "onex.cmd.example.v1"
    grant = {"name": topic, "operation": "READ"}
    reader = {
        "config": {"recorded_run_requests_topic": topic},
        "broker_acl_grants": [{"grants": [grant]}],
    }
    assert not _sends(reader, topic)
    assert _sends({"event_bus": {"publish_topics": [topic]}}, topic)
    assert _sends(
        {"broker_acl_grants": [{"grants": [{**grant, "operation": "WRITE"}]}]}, topic
    )


_CALLER = "LabWorkCaller"
_TOPICS_LOADER = "load_lab_work_topics"


_TOPIC_KEY = "command_topic"
_NODE_NAMES = ("node_lab_work_unit_effect", "LAB_WORK_NODE")


def _topic_key_line(tree: ast.AST) -> int:
    return next(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value == _TOPIC_KEY
    )


def _reads_the_command_topic(tree: ast.AST) -> bool:
    """Code that names this node's contract and takes ``command_topic`` from it.

    The node is named by a string or ``LAB_WORK_NODE``; importing the node's package
    for its models is not a read of its contract.
    """
    walked = list(ast.walk(tree))
    strings = [
        node.value
        for node in walked
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    if _TOPIC_KEY not in strings:
        return False
    names_node = any(
        node.id in _NODE_NAMES for node in walked if isinstance(node, ast.Name)
    )
    imports_node = any(
        "node_lab_work_unit_effect" in name
        for node in walked
        if isinstance(node, ast.Import)
        for name in (alias.name for alias in node.names)
    )
    return (
        names_node
        or (imports_node and "contract.yaml" in strings)
        or any(
            value == name or value.endswith(f".{name}") or f"{name}/" in value
            for value in strings
            for name in _NODE_NAMES
        )
    )


def _owner(path: Path, root: Path) -> str:
    parts = path.relative_to(root).parts
    if parts[:2] == ("omnimarket", "nodes") and len(parts) > 3:
        return parts[2]
    if parts == ("omnimarket", "lab_work", "cli.py"):
        return "onex lab-work run"
    return "/".join(parts)


def _source_senders(root: Path, topic: str) -> dict[str, list[str]]:
    """Owners whose Python code can send the command, each with its ``file:line``.

    Read from the syntax tree, so a docstring or comment names nothing. An owner that
    only reads capacity through the caller, and nowhere calls ``dispatch``, sends nothing.
    ``lab_work/bus.py`` defines the caller and the topics, and is not an owner.
    """
    uses: dict[str, list[str]] = {}
    sends: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        if path.relative_to(root).parts == ("omnimarket", "lab_work", "bus.py"):
            continue
        owner = _owner(path, root)
        text = path.read_text("utf-8")
        # Parsing every file takes minutes: only a file that spells one of these can count.
        words = (_CALLER, _TOPICS_LOADER, ".dispatch", topic, _TOPIC_KEY)
        if not any(w in text for w in words):
            continue
        tree = ast.parse(text)
        # The other way the contract hands the topic out: read the node's contract
        # and take its command topic from it.
        if _reads_the_command_topic(tree):
            sends.add(owner)
            line = f"{path.relative_to(root).as_posix()}:{_topic_key_line(tree)}"
            uses.setdefault(owner, []).append(line)
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.Attribute):
                names = [node.attr]
                if node.attr == "dispatch":
                    sends.add(owner)
            is_topic = isinstance(node, ast.Constant) and node.value == topic
            if is_topic or _TOPICS_LOADER in names:
                sends.add(owner)
            if is_topic or _CALLER in names or _TOPICS_LOADER in names:
                line = f"{path.relative_to(root).as_posix()}:{node.lineno}"
                uses.setdefault(owner, []).append(line)
    return {owner: lines for owner, lines in uses.items() if owner in sends}


def _unnamed_script_senders(root: Path, topic: str, named: set[str]) -> list[str]:
    """Scripts that spell the topic, read the node's contract for it or call the sender."""
    found: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        text = path.read_text("utf-8", errors="replace")
        name = path.relative_to(root).as_posix()
        if name in named:
            continue
        lines = [
            number
            for number, line in enumerate(text.splitlines(), 1)
            if topic in line or _CALLER in line or _TOPICS_LOADER in line
        ]
        if path.suffix == ".py" and _TOPIC_KEY in text:
            tree = ast.parse(text)
            if _reads_the_command_topic(tree):
                lines.append(_topic_key_line(tree))
        found.extend(
            f"{name}:{number} sends the command and is not in command_senders"
            for number in lines
        )
    return found


def _unnamed_senders(root: Path, topic: str, named: set[str]) -> list[str]:
    return [
        f"{line} sends the command and is not in command_senders"
        for owner, lines in _source_senders(root, topic).items()
        if owner not in named
        for line in lines
    ]


@pytest.mark.parametrize(
    ("file", "source", "line"),
    [
        (
            "handlers/extra.py",
            "from omnimarket.lab_work.bus import LabWorkCaller\n\n\n"
            "async def send(bus, unit):\n"
            "    return await LabWorkCaller(bus).dispatch(unit)\n",
            1,
        ),
        (
            "nodes/node_new/handlers/h.py",
            "from omnimarket.lab_work import bus\n\n"
            "topic = bus.load_lab_work_topics().command\n",
            3,
        ),
        ("nodes/node_new/handlers/h.py", 'X = 1\nTOPIC = "cmd.example"\n', 2),
        (
            "nodes/node_new/handlers/h.py",
            "from importlib import resources\nimport yaml\n\n"
            'files = resources.files("omnimarket.nodes.node_lab_work_unit_effect")\n'
            'text = files.joinpath("contract.yaml").read_text()\n'
            'topic = yaml.safe_load(text)["runtime_dispatch"]["command_topic"]\n',
            6,
        ),
        (
            "nodes/node_new/handlers/h.py",
            "from importlib import resources\nimport yaml\n"
            "import omnimarket.nodes.node_lab_work_unit_effect as unit\n\n"
            'text = resources.files(unit).joinpath("contract.yaml").read_text()\n'
            'topic = yaml.safe_load(text)["runtime_dispatch"]["command_topic"]\n',
            6,
        ),
    ],
    ids=["caller", "topics", "literal", "contract", "imported-package"],
)
def test_senders_are_named_or_the_source_check_gives_file_and_line(
    file: str, source: str, line: int, tmp_path: Path
) -> None:
    path = tmp_path / "omnimarket" / file
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")

    found = _unnamed_senders(tmp_path, "cmd.example", set())

    assert f"omnimarket/{file}:{line} " in " ".join(found), found


@pytest.mark.parametrize("suffix", ["py", "sh"])
def test_senders_are_named_also_under_scripts(suffix: str, tmp_path: Path) -> None:
    script = tmp_path / "scripts" / f"send_one.{suffix}"
    script.parent.mkdir()
    script.write_text(
        'TOPIC = "cmd.example"\n' if suffix == "py" else "rpk produce cmd.example\n",
        encoding="utf-8",
    )

    found = _unnamed_script_senders(script.parent, "cmd.example", set())

    assert len(found) == 1, found
    assert f"send_one.{suffix}:1 " in found[0], found


def test_senders_are_named_without_a_capacity_reader(tmp_path: Path) -> None:
    path = tmp_path / "omnimarket" / "nodes" / "node_reader" / "read.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        '"""Uses no dispatch of LabWorkCaller."""\n'
        "from omnimarket.lab_work.bus import LabWorkCaller\n\n\n"
        "async def read(bus):\n"
        "    return await LabWorkCaller(bus).collect(1)\n",
        encoding="utf-8",
    )
    assert _unnamed_senders(tmp_path, "cmd.example", set()) == []
    (path.parent / "send.py").write_text(
        "async def send(caller, unit):\n    await caller.dispatch(unit)\n",
        encoding="utf-8",
    )
    assert _unnamed_senders(tmp_path, "cmd.example", set()) != []


def test_senders_are_named_in_the_contract() -> None:
    contract = yaml.safe_load(
        (_NODES / "node_lab_work_unit_effect" / "contract.yaml").read_text("utf-8")
    )
    senders = {entry["sender"]: entry for entry in contract["command_senders"]}
    command = contract["runtime_dispatch"]["command_topic"]
    writers = {
        path.parent.name
        for path in _NODES.glob("*/contract.yaml")
        if _sends(yaml.safe_load(path.read_text("utf-8")), command)
    }
    assert writers
    assert writers <= set(senders)
    assert _unnamed_senders(_NODES.parents[1], command, set(senders)) == []
    scripts = _HERE.parents[1] / "scripts"
    assert _unnamed_script_senders(scripts, command, set()) == []
    assert set(senders) == {
        "node_lab_fill_orchestrator",
        "node_code_eval_trial_orchestrator",
        "node_lane_work_orchestrator",
        "node_lab_test_harness_effect",
        "node_host_drift_orchestrator",
        "node_host_hygiene_orchestrator",
        "node_convergence_orchestrator",
        "node_gpu_power_caps_effect",
        "node_host_reading_effect",
        "node_dod_verify",
        "onex lab-work run",
        "node_session_recovery_orchestrator",
        "node_morning_ground_state_orchestrator",
    }
    uncovered = {name for name, entry in senders.items() if not entry["covered"]}
    assert uncovered == {
        "node_session_recovery_orchestrator",
        "node_morning_ground_state_orchestrator",
    }
    assert {n for n, e in senders.items() if e["replay_can_change_host"]} == uncovered


class _MovingCaller:
    """A pool whose loads are reversed between the first send and the replay."""

    def __init__(self) -> None:
        self.hosts = ["host-a", "host-b"]
        self.sent: list[tuple[str, str]] = []

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def collect(self, window: float) -> list[object]:
        return []

    def place(self, **_: object) -> object:
        return SimpleNamespace(
            placed=True, host_name=self.hosts.pop(0), describe=lambda: ""
        )

    async def dispatch(self, unit: ModelLabWorkUnitRequest) -> object:
        self.sent.append((unit.work_unit_id, unit.target_host))
        raise LookupError("sent")


def _assert_double_start(caller: _MovingCaller, prefix: str) -> None:
    assert [host for _, host in caller.sent] == ["host-a", "host-b"]
    assert len({unit for unit, _ in caller.sent}) == 1
    assert caller.sent[0][0].startswith(prefix)


def test_senders_are_named_stage2_recovery_replay_starts_twice() -> None:
    from omnimarket.nodes.node_session_recovery_orchestrator.handlers.adapter_deferred_ports import (
        LabWorkDeferredUnit,
    )

    caller = _MovingCaller()
    request = SimpleNamespace(
        session_lane="lane-a",
        compaction_id="c1",
        repo="owner/name",
        commit_sha=_SHA,
        only_host=None,
    )

    async def twice() -> None:
        for _ in range(2):
            with pytest.raises(LookupError):
                await LabWorkDeferredUnit(caller).run("n", "brief", "m", request, 60)

    asyncio.run(twice())
    _assert_double_start(caller, "rec-")


def test_senders_are_named_stage2_morning_replay_starts_twice() -> None:
    from omnimarket.nodes.node_morning_ground_state_orchestrator.handlers.handler_morning_phase_lab_work import (
        HandlerMorningPhaseLabWork,
    )

    caller = _MovingCaller()
    target = SimpleNamespace(
        repo="owner/name",
        commit_sha=_SHA,
        lane="lane-a",
        only_host=None,
        bus_lane=None,
        workspace_root=None,
    )
    run = SimpleNamespace(lab_work=target, correlation_id=uuid.UUID(int=1))
    phase = SimpleNamespace(label="phase", prompt="prompt", model="m")

    async def twice() -> None:
        for _ in range(2):
            handler = HandlerMorningPhaseLabWork(None, caller=caller)
            with pytest.raises(LookupError):
                await handler.run(run, phase)

    asyncio.run(twice())
    _assert_double_start(caller, "mgs-")


# AC9


def _identity_written(monkeypatch: pytest.MonkeyPatch, on: object = True) -> None:
    """The stored setting that lets a serving host write the request's identity."""
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim

    def read(record: str, *_: object) -> object:
        if record != "lab_work_result_identity" or on is None:
            raise LookupError(record)
        return SimpleNamespace(write_request_digest=on)

    monkeypatch.setattr(handler_unit_claim, "load_store_setting", read)


def _own(row: Mapping[str, object]) -> dict[str, object]:
    """What a success of the row's own request names."""
    return {
        "work_unit_id": row["plan_unit_key"],
        "lane": row["lane"],
        "repo": row["repo"],
        "commit_sha": row["revision"],
        "target_host": row["host"],
        "host": row["host"],
        "request_digest": row["request_digest"],
        "status": "completed",
        "exit_code": 0,
    }


def _placed_table() -> tuple[_Table, str, ModelLabWorkUnitRequest]:
    planned = _place(HOST, repo="OmniNode-ai/omnimarket")
    table = _Table()
    (command,) = table.apply(planned)
    assert isinstance(command, ModelLabWorkUnitRequest)
    return table, str(planned["work_unit_id"]), command


def _results(serve: _Serve) -> list[dict[str, object]]:
    return [raw["payload"] for name, raw in serve.seen if name != "taken"]


def test_only_its_own_result_ends_the_row_when_another_command_takes_the_id_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identity_written(monkeypatch)
    table, unit, command = _placed_table()
    foreign = command.model_copy(update={"argv": ["uv", "run", "pytest", "-x"]})
    run = Runner.run

    def run_to_exit_zero(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(update={"exit_code": 0})

    monkeypatch.setattr(Runner, "run", run_to_exit_zero)

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(foreign))
        return serve

    serve = asyncio.run(scenario())
    for _, raw in serve.seen:
        table.apply(raw["payload"])

    row = table.row(unit)
    assert row["state"] in ("sent", "taken"), row
    assert "request_digest" in str(row["detail"]), row


@pytest.mark.parametrize("kind", ["success", "failure"])
def test_only_its_own_result_ends_the_row_of_the_stored_request(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _identity_written(monkeypatch)
    if kind == "failure":
        _fail_after_start(monkeypatch)
    table, unit, command = _placed_table()

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(command))
        return serve

    serve = asyncio.run(scenario())
    for _, raw in serve.seen:
        table.apply(raw["payload"])

    assert table.row(unit)["state"] == "failed"
    (result,) = _results(serve)
    assert result["request_digest"] == table.row(unit)["request_digest"]
    assert result["target_host"] == HOST


@pytest.mark.parametrize(
    "field", ["lane", "repo", "commit_sha", "target_host", "host", "request_digest"]
)
@pytest.mark.parametrize("value", [None, "", "not-the-stored-one", "cut-short"])
@pytest.mark.parametrize("end", ["success", "failure"])
def test_only_its_own_result_ends_the_row_and_each_identity_field_counts(
    field: str, value: str | None, end: str
) -> None:
    table, unit, _ = _placed_table()
    result = _own(table.row(unit))
    if end == "failure":
        result |= {"status": "failed", "exit_code": None, "error_message": "x"}
    if value == "cut-short":
        value = str(result[field])[:-1]
    if value is None:
        del result[field]
    else:
        result[field] = value

    table.apply(result)

    row = table.row(unit)
    assert row["state"] == "sent", row
    named = {"host": "executing_host", "commit_sha": "commit"}.get(field, field)
    assert named in str(row["detail"]), row


def test_only_its_own_result_ends_the_row_not_one_with_arguments_in_another_order() -> (
    None
):
    table, unit, command = _placed_table()
    swapped = command.model_copy(update={"argv": command.argv[::-1]})
    other = {**_own(table.row(unit)), "request_digest": request_digest(swapped)}

    table.apply(other)

    assert table.row(unit)["state"] == "sent"


def test_only_its_own_result_ends_the_row_not_when_both_sides_name_no_digest() -> None:
    table, unit, _ = _placed_table()
    payload, version = table.rows[unit]
    stored = {**json.loads(payload), "request_digest": "", "repo": ""}
    table.rows[unit] = (json.dumps(stored), version)
    result = _own(stored)
    del result["request_digest"]
    del result["repo"]

    table.apply(result)

    row = table.row(unit)
    assert (row["state"], row["request_digest"], row["repo"]) == ("sent", "", "")
    assert "request_digest" in str(row["detail"]), row


@pytest.mark.parametrize("late", ["success", "failure"])
def test_only_its_own_result_ends_the_row_after_a_late_foreign_one_and_once(
    late: str,
) -> None:
    table, unit, _ = _placed_table()
    own = _own(table.row(unit))
    foreign = {**own, "request_digest": "0" * 64}
    if late == "failure":
        foreign |= {"status": "failed", "error_message": "x"}

    table.apply(foreign)
    assert table.row(unit)["state"] == "sent"
    version = table.rows[unit][1]
    table.apply(foreign)
    assert table.rows[unit][1] == version
    table.apply(own)
    ended = table.rows[unit]
    table.apply(own)
    table.apply(foreign)

    assert json.loads(ended[0])["state"] == "finished"
    assert table.rows[unit] == ended


def test_only_its_own_result_ends_the_row_and_an_open_row_starts_nothing_again() -> (
    None
):
    first = _place(HOST)
    table = _Table()
    table.apply(first)
    unit = str(first["work_unit_id"])
    table.apply({**_own(table.row(unit)), "request_digest": "0" * 64})
    for now in (100, 200):
        table.apply({"work_unit_id": unit, "tick_now": now, "limit_seconds": 1})

    assert table.row(unit)["state"] == "not_taken"
    assert table.apply(first) == []
    assert table.apply(_place("host-b")) == []


def _old_model(model: type[BaseModel], *absent: str) -> type[BaseModel]:
    """A reader built before the identity fields: the same fields, extra refused."""
    fields = {
        name: (field.annotation, field)
        for name, field in model.model_fields.items()
        if name not in absent
    }
    return create_model(
        f"Old{model.__name__}", __config__=ConfigDict(extra="forbid"), **fields
    )


@pytest.mark.parametrize("stored", [None, False, True], ids=["unreadable", "off", "on"])
@pytest.mark.parametrize("end", ["success", "failure"])
def test_only_its_own_result_ends_the_row_old_and_new_readers_and_writers(
    stored: bool | None, end: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.models import (
        ModelLabWorkCommandFailure,
        ModelLabWorkUnitReceipt,
    )

    _identity_written(monkeypatch, stored)
    if end == "failure":
        _fail_after_start(monkeypatch)
    command = _command(_request())

    async def scenario() -> list[_Serve]:
        async with _Serve(tmp_path) as first:
            await first.send(command)
        async with _Serve(tmp_path) as cached:
            await cached.send(command)
        # The way back: the setting is taken away and the answer is read again.
        _identity_written(monkeypatch, None)
        async with _Serve(tmp_path) as back:
            await back.send(command)
        return [first, cached, back]

    first, cached, back = asyncio.run(scenario())
    new = ModelLabWorkUnitReceipt if end == "success" else ModelLabWorkCommandFailure
    old = _old_model(
        new, "request_digest", *(["target_host"] if end == "failure" else [])
    )
    (claim,) = _claims(tmp_path)
    digest = json.loads(claim.read_text(encoding="utf-8"))["digest"]
    for serve, written in (
        (first, stored is True),
        (cached, stored is True),
        (back, False),
    ):
        (payload,) = _results(serve)
        new.model_validate(payload)  # new reader, either writer
        if written:
            assert payload["request_digest"] == digest
            with pytest.raises(ValidationError):
                old.model_validate(payload)
        else:
            assert "request_digest" not in payload
            assert end == "success" or "target_host" not in payload
            old.model_validate(payload)  # old reader, new writer
    # Old writer, new reader: a message with no such key is read.
    (payload,) = _results(back)
    assert new.model_validate(payload).request_digest is None


def test_only_its_own_result_ends_the_row_and_no_null_key_is_serialized() -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.models import (
        ModelLabWorkCommandFailure,
        ModelLabWorkUnitReceipt,
    )

    receipt = ModelLabWorkUnitReceipt(
        work_unit_id=_UNIT,
        target_host=HOST,
        host=HOST,
        repo="owner/name",
        commit_sha=_SHA,
        status="completed",
    )
    for model in (receipt, ModelLabWorkCommandFailure()):
        assert "request_digest" not in model.model_dump(mode="json")
        assert "request_digest" not in model.model_dump_json()
    assert "target_host" not in ModelLabWorkCommandFailure().model_dump_json()


def test_other_request_is_refused_also_when_the_two_digests_begin_alike(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_unit_claim import (
        FileUnitClaims,
    )

    claims = FileUnitClaims(tmp_path / "claims")
    claims.claim(_UNIT, "a" * 63 + "0", "first")

    assert claims.claim(_UNIT, "a" * 63 + "1", "second").answer == "different"


def test_first_caller_gets_its_result_and_no_refusal_for_its_changed_redelivery(
    tmp_path: Path,
) -> None:
    first = _command(_request())
    changed = first.model_copy(
        update={
            "payload": _request(timeout_seconds=61).model_dump(
                mode="json", exclude_none=True
            )
        }
    )

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(first, changed)
        return serve

    serve = asyncio.run(scenario())
    # A refusal parented to the first command would end its caller's wait.
    assert serve.answers() == []
    assert serve.results() == [("success", str(first.envelope_id))]


# AC2: no environment value in any text

#: Invented and secret-looking. Kept in a name: a logged frame quotes its source line.
_SHORT_VALUE = "q7x"


def test_other_request_is_refused_and_no_short_environment_value_in_an_exception_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(self: Runner, request: ModelLabWorkUnitRequest, host_name: str) -> object:
        raise ValueError(f"rejected token {_SHORT_VALUE}")

    monkeypatch.setattr(Runner, "run", fail)
    command = _command(_request(argv=["env", "TOKEN=q7x", "uv", "run", "pytest"]))

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(command)
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    assert serve.results(), serve.seen
    assert "q7x" not in json.dumps(serve.seen)
    assert "q7x" not in caplog.text


def test_other_request_is_refused_and_no_short_environment_value_in_a_receipt_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = Runner.run

    def describe(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(update={"detail": f"rejected token {_SHORT_VALUE}"})

    monkeypatch.setattr(Runner, "run", describe)
    command = _command(_request(argv=["env", "TOKEN=q7x", "uv", "run", "pytest"]))

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(command)
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    assert serve.results(), serve.seen
    assert "q7x" not in json.dumps(serve.seen)
    assert "q7x" not in caplog.text


def test_other_request_is_refused_and_an_unread_assignment_is_not_quoted_by_a_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = Runner.run

    def describe(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(update={"detail": f"lost: {request.argv}"})

    monkeypatch.setattr(Runner, "run", describe)
    command = _command(_request(argv=["env", "api-key=q7xq7x", "zq-tool"]))

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(command)
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    assert serve.results(), serve.seen
    assert "q7xq7x" not in json.dumps(serve.seen)
    assert "q7xq7x" not in caplog.text


def test_other_request_is_refused_and_a_validation_refusal_names_the_field_and_no_value(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    command = _command(_request(argv=["uv", "run", "pytest"]))
    command = command.model_copy(
        update={"payload": {**command.payload, "lane": "q7x secret!"}}
    )

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(command)
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    assert serve.results(), serve.seen
    assert "q7x" not in json.dumps(serve.seen)
    assert "q7x" not in caplog.text
    said = [
        str(raw["payload"]["error_message"])
        for name, raw in serve.seen
        if name == "failure"
    ]
    assert any("lane (value_error)" in message for message in said), said


def test_other_request_is_refused_and_a_changed_byte_count_is_another_digest() -> None:
    unset, small, large = (
        _request(),
        _request(receipt_output_bytes=1000),
        _request(receipt_output_bytes=2000),
    )

    assert "receipt_output_bytes" not in unset.model_dump(exclude_none=True)
    assert len({request_digest(r) for r in (unset, small, large)}) == 3


def test_other_request_is_refused_and_an_unexpected_fault_logs_no_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim

    def fail(*_: object) -> None:
        raise RuntimeError(f"rejected token {_SHORT_VALUE}")

    monkeypatch.setattr(handler_unit_claim.FileUnitClaims, "claim", fail)

    async def scenario() -> None:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())
    assert "command processing failed: RuntimeError" in caplog.text
    assert "q7x" not in caplog.text


def test_other_request_is_refused_and_the_refusal_names_the_digest(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            await serve.send(_command(_request()))
            await serve.send(_command(_request(timeout_seconds=61)))
        return serve

    with caplog.at_level(logging.DEBUG):
        serve = asyncio.run(scenario())
    said = [
        str(raw["payload"]["detail"])
        for name, raw in serve.seen
        if name == "taken" and raw["payload"].get("answer") == "other_request"
    ]
    assert len(said) == 1
    assert "request_digest differs" in said[0]
    assert "(request_digest differs), refused" in caplog.text


def test_first_caller_gets_its_result_and_no_second_caller_gets_another_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Runner.run

    def print_the_unit(
        self: Runner, request: ModelLabWorkUnitRequest, host_name: str
    ) -> object:
        receipt = run(self, request, host_name)
        return receipt.model_copy(update={"output_tail": request.work_unit_id})

    monkeypatch.setattr(Runner, "run", print_the_unit)
    units = [f"{_UNIT}-one", f"{_UNIT}-two"]
    commands = [_command(_request(work_unit_id=unit)) for unit in units]
    again = [_command(_request(work_unit_id=unit)) for unit in units]

    async def scenario() -> _Serve:
        async with _Serve(tmp_path) as serve:
            for command in (*commands, *again):
                await serve.send(command)
        return serve

    serve = asyncio.run(scenario())
    got = {
        str(raw["parent_envelope_id"]): str(raw["payload"]["output_tail"])
        for name, raw in serve.seen
        if name == "success"
    }
    assert got == {
        str(command.envelope_id): unit
        for command, unit in zip([*commands, *again], units * 2, strict=True)
    }
