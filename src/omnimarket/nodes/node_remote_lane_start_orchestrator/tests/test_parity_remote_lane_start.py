# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane start pair decides the same on the in-memory bus and on a Redpanda bus (plan G-NODE point 5).

Each scenario's facts (the request, the pool, the engine's scripted exits and whether the claim is refused) travel as a
JSON message on the bus under test; the consumer rebuilds the request, runs ``HandlerRemoteLaneStartOrchestrator`` over
the scripted lane host transport and publishes the decision projection back as a JSON message. The projection of a
scenario is the result's status, exit code, host, host commands and terminal kind plus the count of CLAIM and TERMINAL
rows that landed (time and run id are not in it). The parity run's own comparison (``compare_runs``) judges the
in-memory run against the Redpanda run.

The in-memory leg runs everywhere. The Redpanda leg runs against the broker the lab names in
``FLOOR_FILL_PARITY_BOOTSTRAP`` (a plaintext lab broker the caller started for the proof, never the dev lane's):

    FLOOR_FILL_PARITY_BOOTSTRAP=<host:port> uv run pytest -k remote_lane_start -q -m "floor_fill_parity and kafka"
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_binding_parity_orchestrator.handlers.handler_compare_runs import (
    compare_runs,
)
from omnimarket.nodes.node_binding_parity_orchestrator.models.model_parity import (
    ModelScenarioRow,
    ModelScenarioRun,
)
from omnimarket.nodes.node_binding_parity_orchestrator.overlay import (
    ModelFactoryBindingsOverlay,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    ModelRemoteLaneStartRunRequest,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
    build_rig,
    engine_ok_logs,
    exits,
    host_reading,
    install_overlay,
    pool_with,
    run_request,
)

pytestmark = [pytest.mark.unit, pytest.mark.floor_fill_parity]

BOOTSTRAP_ENV = "FLOOR_FILL_PARITY_BOOTSTRAP"
NODE = "remote_lane_start"
TIMEOUT_S = 30.0
OVERLAY = ModelFactoryBindingsOverlay.model_validate(
    {
        "profiles": [{"id": "inmemory", "baseline": True}, {"id": "redpanda"}],
        "bindings": {"inmemory": {"BUS": "inmemory"}, "redpanda": {"BUS": "redpanda"}},
        "proof_bindings": ["inmemory", "redpanda"],
    }
)

# ---------------------------------------------------------------- the scenarios, as facts


def scenarios() -> dict[str, dict[str, Any]]:
    """Each scenario: the request, the pool's host names, whether the claim is refused, the engine's exits."""

    def facts(
        *,
        hosts: tuple[str, ...] = ("host-a",),
        refuse_claim: bool = False,
        engine_exits: tuple[int | None, ...] = (),
        final_pr: bool = False,
    ) -> dict[str, Any]:
        return {
            "request": run_request().model_dump(mode="json"),
            "hosts": list(hosts),
            "refuse_claim": refuse_claim,
            "exits": list(engine_exits),
            "final_pr": final_pr,
        }

    return {
        "placed": facts(engine_exits=(0,), final_pr=True),
        "no-host": facts(hosts=()),
        "claim-refused": facts(refuse_claim=True),
        "engine-fails": facts(engine_exits=(3,)),
    }


# ---------------------------------------------------------------- the node, as a consumer runs it


def _rows(ledger: Path, kind: str) -> int:
    if not ledger.exists():
        return 0
    return sum(
        1
        for row in ledger.read_text(encoding="utf-8").splitlines()
        if f" | {kind} | " in row
    )


def run_start(
    facts: dict[str, Any], root: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """Rebuild the request from the facts, run the orchestrator over scripted seams, project the decision."""
    install_overlay(monkeypatch, root)
    transport_kwargs: dict[str, object] = {}
    if facts["exits"]:
        transport_kwargs["exits"] = exits(*facts["exits"])
    if facts["final_pr"]:
        transport_kwargs["log_batches"] = engine_ok_logs()
    rig = build_rig(
        root,
        pool=pool_with(*(host_reading(name) for name in facts["hosts"])),
        transport_kwargs=transport_kwargs,
        refuse_claim=facts["refuse_claim"],
    )
    result = rig.handler.handle(
        ModelRemoteLaneStartRunRequest.model_validate(facts["request"])
    )
    return {
        "status": result.status.value,
        "exit_code": result.exit_code,
        "host": result.host,
        "host_commands": list(result.host_commands),
        "terminal_kind": result.terminal_kind,
        "claim_rows": _rows(rig.ledger, "CLAIM"),
        "terminal_rows": _rows(rig.ledger, "TERMINAL"),
    }


class Consumer:
    """The node's consumer: one fresh root per request, so no ledger dedup carries over between scenarios or legs."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.monkeypatch = monkeypatch

    def decide(self, payload: dict[str, Any]) -> dict[str, Any]:
        decision = run_start(
            payload["facts"], self.root / payload["scenario"], self.monkeypatch
        )
        return {"id": payload["id"], "decision": decision}


# ---------------------------------------------------------------- the buses


class Bus:
    """Carry one JSON request to the node's consumer and the JSON decision back."""

    async def start(self, consumer: Consumer) -> None: ...

    async def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    async def stop(self) -> None: ...


class InmemoryBus(Bus):
    def __init__(self) -> None:
        self.bus = EventBusInmemory(
            environment="remote-lane-start-parity", group="parity"
        )
        self.waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.prefix = uuid.uuid4().hex

    async def start(self, consumer: Consumer) -> None:
        await self.bus.start()

        async def serve(message: Any) -> None:
            reply = consumer.decide(json.loads(message.value))
            await self.bus.publish(
                f"{self.prefix}.res", None, json.dumps(reply).encode()
            )

        await self.bus.subscribe(
            f"{self.prefix}.{NODE}.req", on_message=serve, group_id=f"serve-{NODE}"
        )

        async def answer(message: Any) -> None:
            reply = json.loads(message.value)
            self.waiting.pop(reply["id"]).set_result(reply)

        await self.bus.subscribe(
            f"{self.prefix}.res", on_message=answer, group_id="ask"
        )

    async def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.waiting[payload["id"]] = future
        await self.bus.publish(
            f"{self.prefix}.{NODE}.req", None, json.dumps(payload).encode()
        )
        return await asyncio.wait_for(future, TIMEOUT_S)

    async def stop(self) -> None:
        await self.bus.close()


class RedpandaBus(Bus):
    def __init__(self, bootstrap: str) -> None:
        self.bootstrap = bootstrap
        self.prefix = f"remote-lane-start-parity-{uuid.uuid4().hex}"
        self.tasks: list[asyncio.Task[None]] = []
        self.consumers: list[Any] = []
        self.waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def start(self, consumer: Consumer) -> None:
        from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

        self.producer = AIOKafkaProducer(
            bootstrap_servers=self.bootstrap, security_protocol="PLAINTEXT"
        )
        await self.producer.start()

        async def consume(topic: str, handle: Callable[[dict[str, Any]], Any]) -> None:
            kafka_consumer = AIOKafkaConsumer(
                topic,
                bootstrap_servers=self.bootstrap,
                security_protocol="PLAINTEXT",
                group_id=f"{self.prefix}-{topic}",
                auto_offset_reset="earliest",
            )
            await kafka_consumer.start()
            self.consumers.append(kafka_consumer)
            async for message in kafka_consumer:
                await handle(json.loads(message.value))

        async def serve(request: dict[str, Any]) -> None:
            reply = consumer.decide(request)
            await self.producer.send_and_wait(
                f"{self.prefix}.res", json.dumps(reply).encode()
            )

        async def answer(reply: dict[str, Any]) -> None:
            future = self.waiting.pop(reply["id"], None)
            if future is not None:
                future.set_result(reply)

        self.tasks.append(
            asyncio.create_task(consume(f"{self.prefix}.{NODE}.req", serve))
        )
        self.tasks.append(asyncio.create_task(consume(f"{self.prefix}.res", answer)))
        await asyncio.sleep(3.0)  # let the consumers join their topics

    async def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.waiting[payload["id"]] = future
        await self.producer.send_and_wait(
            f"{self.prefix}.{NODE}.req", json.dumps(payload).encode()
        )
        return await asyncio.wait_for(future, TIMEOUT_S)

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        for kafka_consumer in self.consumers:
            await kafka_consumer.stop()
        await self.producer.stop()


# ---------------------------------------------------------------- the run


async def run_over(
    bus: Bus,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    binding: str,
) -> ModelScenarioRun:
    await bus.start(Consumer(root, monkeypatch))
    try:
        rows = []
        for name, facts in scenarios().items():
            payload = {"id": uuid.uuid4().hex, "scenario": name, "facts": facts}
            reply = await bus.call(payload)
            rows.append(
                ModelScenarioRow(
                    key=name, content=json.dumps(reply["decision"], sort_keys=True)
                )
            )
    finally:
        await bus.stop()
    return ModelScenarioRun(
        profile_id=profile,
        binding=binding,
        proof_eligible=True,
        verdicts=("PASS",),
        rows=tuple(rows),
        counts={"decisions": len(rows)},
    )


def in_process(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    return {
        name: json.dumps(run_start(facts, root / name, monkeypatch), sort_keys=True)
        for name, facts in scenarios().items()
    }


def make_bus(binding: str) -> Bus:
    if binding == "inmemory":
        return InmemoryBus()
    return RedpandaBus(os.environ[BOOTSTRAP_ENV])


def parity_run(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, profiles: tuple[str, ...]
) -> tuple[ModelScenarioRun, ...]:
    chosen = ModelFactoryBindingsOverlay.model_validate(
        {
            "profiles": [p.model_dump() for p in OVERLAY.profiles if p.id in profiles],
            "bindings": {p: OVERLAY.bindings[p] for p in profiles},
            "proof_bindings": list(OVERLAY.proof_bindings),
        }
    )
    return tuple(
        asyncio.run(
            run_over(
                make_bus(chosen.binding_id(profile.id, "BUS")),
                root / profile.id,
                monkeypatch,
                profile.id,
                chosen.binding_id(profile.id, "BUS"),
            )
        )
        for profile in chosen.profiles
    )


# ---------------------------------------------------------------- the tests


def test_remote_lane_start_parity_decisions_are_what_the_start_sequence_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions = {k: json.loads(v) for k, v in in_process(tmp_path, monkeypatch).items()}
    placed = decisions["placed"]
    assert (placed["status"], placed["exit_code"], placed["host"]) == (
        "done",
        0,
        "host-a",
    )
    assert placed["terminal_kind"] == "TERMINAL"
    assert (placed["claim_rows"], placed["terminal_rows"]) == (1, 1)
    assert placed["host_commands"][:2] == [
        "host:prepare_worktree",
        "host:start_engine_detached",
    ]
    no_host = decisions["no-host"]
    assert (no_host["status"], no_host["exit_code"]) == ("no-host", 75)
    assert (no_host["claim_rows"], no_host["terminal_rows"]) == (0, 0)
    assert no_host["host_commands"] == []
    refused = decisions["claim-refused"]
    assert (refused["status"], refused["exit_code"]) == ("claim-refused", 70)
    assert refused["host_commands"] == []
    assert refused["terminal_rows"] == 0
    failed = decisions["engine-fails"]
    assert (failed["status"], failed["exit_code"]) == ("lane-error", 1)
    assert (failed["claim_rows"], failed["terminal_rows"]) == (1, 1)


def test_remote_lane_start_parity_in_memory_bus_matches_the_in_process_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [run] = parity_run(tmp_path / "bus", monkeypatch, profiles=("inmemory",))
    assert {row.key: row.content for row in run.rows} == in_process(
        tmp_path / "direct", monkeypatch
    )
    assert len(run.rows) == len(scenarios())


@pytest.mark.kafka
@pytest.mark.integration
def test_remote_lane_start_parity_redpanda_overlay_matches_the_in_memory_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not os.environ.get(BOOTSTRAP_ENV):
        pytest.skip(f"Kafka not reachable: {BOOTSTRAP_ENV} names no lab broker")
    runs = parity_run(tmp_path, monkeypatch, profiles=("inmemory", "redpanda"))
    result = compare_runs(runs)
    assert result.passed, result.first_difference
    assert {row.key: row.content for row in runs[1].rows} == in_process(
        tmp_path / "direct", monkeypatch
    )
    assert len(runs[1].rows) == len(scenarios())
