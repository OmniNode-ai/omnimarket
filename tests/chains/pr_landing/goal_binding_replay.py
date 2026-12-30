# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One phase of a landing history replay, run in its own process (OMN-28612).

A phase dispatches messages through the dispatch callback the runtime builds for
the orchestrator's contract (``state_io`` load, handle, codec flush, compare and
set, in-row outbox) over a real PostgreSQL table. It imports only names that
exist both before and after the goal binding, so the same file runs under either
source tree; ``PYTHONPATH`` picks the tree and the answer names it.

GitHub, the ledger gate facts, the arm gate and the check classifier are
stand-ins: their answers are built from the commands the phase published.

The process reads one phase per line of JSON and runs each in a child it forks
after the imports, so every phase starts with no handler, pool or loop from an
earlier one, as after a restart. Each result is one line on stdout:

* ``setting`` is ``unset`` (the handler's own default switch, no store
  configured), ``off`` or ``on`` (the real switch over a store held here);
* ``deliver`` is the recorded messages to feed, or null to record the scenario
  up to the arm, whose outbox publish fails: the row keeps its committed
  command, as after a process that died before clearing it;
* ``lose_clearing`` names a recorded message whose first delivery fails the same
  way, and ``then_settle`` answers the last command published, after ``deliver``.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import asyncpg
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

import omnimarket
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    CONTRACT_PATH,
)

# Verbatim from omnibase_infra docker/migrations/forward/108_create_pr_landing_workflow_state.sql.
TABLE_DDL = """
CREATE TABLE IF NOT EXISTS public.pr_landing_workflow_state (
    landing_key       TEXT PRIMARY KEY,
    tenant_id         TEXT NOT NULL,
    state             TEXT NOT NULL,
    in_flight         BOOLEAN NOT NULL DEFAULT FALSE,
    payload           JSONB NOT NULL,
    version           INTEGER NOT NULL DEFAULT 0,
    pending_emissions JSONB,
    publish_attempts  INTEGER NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""
_SELECT_ROW = (
    "SELECT payload::text AS payload, pending_emissions::text AS pending, "
    "in_flight, version FROM public.pr_landing_workflow_state"
)
_ARM_STEP = 3
_BINDING_HANDLER = (
    "omnimarket.nodes.node_pr_landing_orchestrator.orchestration."
    "handler_pr_landing_goal_binding"
)


class _Bus(EventBusInmemory):
    """The in-memory bus, recording each publish; it can lose one."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[dict[str, Any]] = []
        self.failing = False

    async def publish_envelope(
        self,
        envelope: Any,
        topic: str,
        key: bytes | None = None,
        **kwargs: Any,
    ) -> None:
        if self.failing:
            msg = "the process stopped before the publish was cleared"
            raise ConnectionError(msg)
        self.published.append(
            {"topic": topic, "payload": envelope.payload.model_dump(mode="json")}
        )


class _SettingStore:
    """The settings store of this test only, holding the one document."""

    def __init__(self, write: bool) -> None:
        self._write = write

    async def read_current(self, overlay_id: str) -> Mapping[str, object]:
        return {"document": {"write_goal_binding": self._write}}


def _handler(setting: str) -> Any:
    from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
        HandlerPrLandingOrchestrator,
    )
    from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
        ArmingGate,
        FixedClassifier,
        passing_gate_facts,
    )

    switches: dict[str, Any] = {}
    # A version from before the change has no such handler and takes no switch:
    # it runs as it is, and the case then reads that the binding is missing.
    if setting != "unset" and importlib.util.find_spec(_BINDING_HANDLER):
        switches["goal_binding_switch"] = importlib.import_module(
            _BINDING_HANDLER
        ).HandlerPrLandingGoalBinding(store=_SettingStore(setting == "on"), environ={})
    return HandlerPrLandingOrchestrator(
        arm_gate=ArmingGate(),
        classifier=FixedClassifier(),
        gate_facts=passing_gate_facts(),
        **switches,
    )


class _Lander:
    """The contract's routes, each wired as the runtime wires a state_io node."""

    def __init__(self, dsn: str, setting: str) -> None:
        from omnibase_infra.runtime.auto_wiring import handler_wiring

        os.environ["OMNIBASE_INFRA_DB_URL"] = dsn
        contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        self.bus = _Bus()
        handler = _handler(setting)
        topics = {
            str(row["event_type"]): str(row["topic"])
            for row in contract["published_events"]
        }
        self._callbacks: dict[str, Any] = {}
        for route in contract["handler_routing"]["handlers"]:
            model = route["event_model"]
            self._callbacks[model["name"]] = (
                handler_wiring._make_stateful_dispatch_callback(
                    handler,
                    _model_ref(model),
                    contract["state_io"],
                    event_bus=self.bus,
                    output_topic_map=topics,
                )
            )

    async def deliver(self, message: Mapping[str, Any]) -> None:
        envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
            envelope_id=message["envelope_id"],
            correlation_id=message["correlation_id"],
            payload=message["payload"],
        )
        await self._callbacks[message["model"]](envelope)


def _model_ref(model: Mapping[str, str]) -> Any:
    from omnibase_infra.runtime.auto_wiring.models.model_handler_ref import (
        ModelHandlerRef,
    )

    return ModelHandlerRef(name=model["name"], module=model["module"])


@dataclass(frozen=True)
class _Recorded:
    """A message as recorded: its class, its wire payload and fixed envelope ids."""

    model: str
    envelope_id: str
    correlation_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class _Answered:
    """What one phase reports: its tree, its messages and each step's row."""

    tree: str
    messages: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    row_refusals: list[str]


def _message(step: int, message: Any) -> dict[str, Any]:
    return asdict(
        _Recorded(
            model=type(message).__name__,
            envelope_id=str(uuid5(NAMESPACE_URL, f"omn28612/envelope/{step}")),
            correlation_id=str(uuid5(NAMESPACE_URL, f"omn28612/correlation/{step}")),
            payload=message.model_dump(mode="json", exclude_unset=True),
        )
    )


_SETTLE_STEP = _ARM_STEP + 1


def _scenario_message(step: int, published: list[dict[str, Any]]) -> Any:
    """The next message of the scenario, answering the last command published."""
    from omnimarket.nodes.node_pr_landing_github_effect.models import (
        ModelPrLandingGithubRequest,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
        ModelPrLandingGoalJudgedIngress,
    )
    from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
        HEAD_1,
        PR,
        REPO,
        T0,
        answer,
        check_run,
        pr_fact,
        prompt,
    )

    commands = [c for c in published if "operation" in c["payload"]]
    last = (
        ModelPrLandingGithubRequest.model_validate(commands[-1]["payload"])
        if commands
        else None
    )
    fixed = str(uuid5(NAMESPACE_URL, f"omn28612/message/{step}"))
    if step == 0:
        return prompt(correlation_id=fixed)
    if step == 2:
        return ModelPrLandingGoalJudgedIngress.model_validate(
            {
                "correlation_id": fixed,
                "repository": REPO,
                "pr_number": PR,
                "head_sha": HEAD_1,
                "verdict": "admitted",
                "observed_at": T0,
            }
        )
    assert last is not None, f"step {step} has no command to answer"
    if step == 1:
        return answer(last, pr_state=pr_fact())
    if step == _ARM_STEP:
        return answer(last, check_runs=(check_run("ci", 1, 1),))
    return answer(last)


async def _read_row(connection: asyncpg.Connection) -> dict[str, Any] | None:
    found = await connection.fetchrow(_SELECT_ROW)
    if found is None:
        return None
    return {
        "payload": json.loads(found["payload"]),
        "pending": json.loads(found["pending"]) if found["pending"] else None,
        "in_flight": found["in_flight"],
        "version": found["version"],
    }


async def run_phase(phase: Mapping[str, Any]) -> dict[str, Any]:
    """Deliver the phase's messages in order; report each row and publish."""
    connection = await asyncpg.connect(phase["dsn"])
    try:
        lander = _Lander(phase["dsn"], phase["setting"])
        deliver = phase["deliver"]
        queue: list[dict[str, Any] | None] = (
            [None] * (_ARM_STEP + 1) if deliver is None else list(deliver)
        )
        if phase.get("then_settle"):
            queue.append(None)
        messages: list[dict[str, Any]] = []
        steps: list[dict[str, Any]] = []
        published: list[dict[str, Any]] = []
        lost: set[str] = set()
        for index, recorded in enumerate(queue):
            if recorded is None:
                number = index if deliver is None else _SETTLE_STEP
                message = _message(number, _scenario_message(number, published))
            else:
                message = recorded
            messages.append(message)
            envelope_id = message["envelope_id"]
            losing = envelope_id not in lost and (
                envelope_id == phase.get("lose_clearing")
                or (deliver is None and index == _ARM_STEP)
            )
            if losing:
                lost.add(envelope_id)
            lander.bus.failing = losing
            before = len(lander.bus.published)
            step: dict[str, Any] = {"refused": None, "lost_clearing": False}
            try:
                await lander.deliver(message)
            except Exception as exc:
                if losing and type(exc).__name__ == "BoundaryPublishError":
                    step["lost_clearing"] = True
                else:
                    step["refused"] = f"{type(exc).__name__}: {exc}"
            step["row"] = await _read_row(connection)
            published.extend(lander.bus.published[before:])
            step["published"] = lander.bus.published[before:]
            steps.append(step)
        # A committed row is read back through the codec this tree declares.
        refused_rows = _decode_refusals(steps)
        return asdict(
            _Answered(
                tree=str(Path(omnimarket.__file__).resolve().parent),
                messages=messages,
                steps=steps,
                row_refusals=refused_rows,
            )
        )
    finally:
        await connection.close()


def _decode_refusals(steps: list[dict[str, Any]]) -> list[str]:
    codec_ref = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["state_io"][
        "codec"
    ]
    codec = getattr(importlib.import_module(codec_ref["module"]), codec_ref["name"])()
    refusals: list[str] = []
    for index, step in enumerate(steps):
        if step["row"] is None:
            continue
        try:
            codec.decode(json.dumps(step["row"]["payload"]))
        except ValueError as exc:
            refusals.append(f"step {index}: {type(exc).__name__}: {exc}")
    return refusals


def _preload() -> None:
    """Import what a phase imports, so a fork does not pay for it again."""
    for name in (
        "omnibase_infra.runtime.auto_wiring.handler_wiring",
        "omnimarket.nodes.node_pr_landing_orchestrator.handlers",
        "tests.unit.nodes.node_pr_landing_orchestrator._builders",
    ):
        importlib.import_module(name)


def main() -> None:
    _preload()
    for line in sys.stdin:
        child = os.fork()
        if child == 0:
            result = asyncio.run(run_phase(json.loads(line)))
            sys.stdout.write("PHASE-RESULT " + json.dumps(result) + "\n")
            sys.stdout.flush()
            os._exit(0)
        _, status = os.waitpid(child, 0)
        if status != 0:
            sys.stdout.write("PHASE-FAILED " + str(status) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
