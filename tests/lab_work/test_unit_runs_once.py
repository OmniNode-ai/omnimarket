# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One unit of work runs once on its pool host, however often its command arrives (OMN-28560)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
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

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_work_unit_effect import (
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
    ModelLabWorkUnitRequest,
)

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


# AC2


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
    ],
    ids=["argument-order", "tools", "draft", "revision", "time-limit"],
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
    assert by_parent[first] == by_parent[second]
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

    table.apply(
        {"work_unit_id": unit, "taken_by": "host-a", "answer": "outcome_unknown"}
    )
    assert table.row(unit)["state"] == "outcome_unknown"
    assert table.apply(planned) == []
    table.apply({"work_unit_id": unit, **late})
    assert table.row(unit)["state"] == state


def test_claims_are_removed_only_past_a_stored_retention(tmp_path: Path) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim

    claims = handler_unit_claim.FileUnitClaims(tmp_path)
    claims.claim(_UNIT, "digest", "command")
    claims.finish(_UNIT, "success", {})
    os.utime(tmp_path / f"{_UNIT}.json", (0, 0))

    assert handler_unit_claim.claim_retention_seconds(900) is None
    assert claims.purge(int(datetime.now(UTC).timestamp()) * 2) == 0
    assert claims.purge(1000) == 1
    assert claims.claim(_UNIT, "digest", "command").answer == "new"


# AC6


def test_senders_are_named_in_the_contract() -> None:
    contract = yaml.safe_load(
        (_NODES / "node_lab_work_unit_effect" / "contract.yaml").read_text("utf-8")
    )
    senders = {entry["sender"]: entry for entry in contract["command_senders"]}
    command = contract["runtime_dispatch"]["command_topic"]
    writers = {
        path.parent.name
        for path in _NODES.glob("*/contract.yaml")
        if command in path.read_text("utf-8")
    }
    assert writers - {"node_lab_work_unit_effect"} <= set(senders)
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
