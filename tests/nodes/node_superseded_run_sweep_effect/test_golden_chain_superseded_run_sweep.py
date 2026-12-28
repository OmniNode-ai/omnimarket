# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The superseded-run sweep step of the landing pass (OMN-27690).

Rows are those the landing controller script recorded in ticks 16464 to 16763:
superseded_run_sweep error (ticks 16600 and 16633) and skipped (ticks 16600 and
16601). The decision log was not readable on the host that wrote this test, so
each row is built from the controller code at its cited line (one per kind and
outcome); the counts the recorded ticks hold are pinned by the act inventory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_superseded_run_cancel_effect.models import (
    ModelSupersededRunSweepResult,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.handlers.handler_superseded_run_sweep import (
    HandlerSupersededRunSweep,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
    ModelSweepRun,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.protocols import (
    ProtocolSweepClock,
    ProtocolSweepProcesses,
    ProtocolSweepRunner,
    ProtocolSweepStateStore,
    ProtocolSweepToken,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
CORR = UUID("00000000-0000-4000-a000-0000000000b1")
HEAD = "a" * 40
HEADS = {
    "OmniNode-ai/omniclaude": (("omniclaude#1", HEAD),),
    "OmniNode-ai/omnimarket": (("omnimarket#2", HEAD),),
}


class _Store:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def read(self, key: str) -> dict[str, Any] | None:
        return self.rows.get(key)

    async def write(self, key: str, value: dict[str, Any]) -> None:
        self.rows[key] = value

    async def delete(self, key: str) -> None:
        self.rows.pop(key, None)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


class _Runner:
    """Starts the cancel node per repository; ``fail`` names the repositories it fails for."""

    def __init__(
        self, clock: _Clock, fail: tuple[str, ...] = (), cost: float = 1.0
    ) -> None:
        self.clock = clock
        self.fail = fail
        self.cost = cost
        self.started: list[str] = []

    async def run(
        self, repo: str, timeout_s: float, *, dry_run: bool = False
    ) -> ModelSweepRun:
        self.started.append(repo)
        self.clock.now += self.cost
        if repo in self.fail:
            return ModelSweepRun(failure="rc=1 reason=boom", elapsed_s=self.cost)
        return ModelSweepRun(
            result=ModelSupersededRunSweepResult(
                correlation_id=CORR, repo=repo, dry_run=False, runs_read=0
            ),
            elapsed_s=self.cost,
        )


class _Token:
    def __init__(self, value: str) -> None:
        self.value = value

    async def token(self) -> str:
        return self.value


class _Sweeps:
    """Records each started sweep; ``live`` holds the ids still running."""

    def __init__(self) -> None:
        self.started: list[int] = []
        self.live: set[int] = set()

    def start(self, sweep: Coroutine[Any, Any, Any]) -> int:
        sweep.close()
        self.started.append(4242)
        self.live.add(4242)
        return 4242

    def alive(self, sweep_id: int) -> bool:
        return sweep_id in self.live

    async def drain(self) -> None:
        return None


class _Container:
    def __init__(self, ports: dict[type[Any], Any]) -> None:
        self.ports = ports

    def get_service_optional(self, key: type[Any]) -> Any:
        return self.ports.get(key)


def _handler(
    store: _Store,
    runner: _Runner,
    clock: _Clock,
    token: str = "t",
    sweeps: _Sweeps | None = None,
) -> HandlerSupersededRunSweep:
    container = _Container(
        {
            ProtocolSweepRunner: runner,
            ProtocolSweepStateStore: store,
            ProtocolSweepToken: _Token(token),
            ProtocolSweepClock: clock,
            ProtocolSweepProcesses: sweeps,
        }
    )
    return HandlerSupersededRunSweep(cast(ModelONEXContainer, container))


def _req(tick: int, **kw: Any) -> ModelSupersededRunSweepStepRequest:
    return ModelSupersededRunSweepStepRequest(
        correlation_id=CORR, tick=tick, heads=HEADS, **kw
    )


def _kinds(rows: Any) -> list[tuple[str, str]]:
    return [(r.kind, r.outcome) for r in rows]


def test_sweep_error_when_token_unresolved_tick_16600() -> None:
    clock = _Clock()
    runner = _Runner(clock)
    out = asyncio.run(_handler(_Store(), runner, clock, token="").sweep(_req(16600)))
    assert _kinds(out.outcomes) == [("superseded_run_sweep", "error")]
    row = out.outcomes[0]
    assert row.subject == ""
    assert row.repos == tuple(sorted(HEADS))
    assert row.detail.startswith("GITHUB_TOKEN unresolved")
    assert runner.started == []


def test_sweep_skipped_after_a_tick_that_failed_for_every_repository_tick_16601() -> (
    None
):
    clock = _Clock()
    store = _Store()
    asyncio.run(_handler(store, _Runner(clock), clock, token="").sweep(_req(16600)))
    runner = _Runner(clock)
    out = asyncio.run(_handler(store, runner, clock).sweep(_req(16601)))
    assert _kinds(out.outcomes) == [("superseded_run_sweep", "skipped")]
    assert out.outcomes[0].detail.startswith(
        "tick 16600 failed for every repository it tried: GITHUB_TOKEN unresolved"
    )
    assert runner.started == []
    # and the tick after tries again
    again = asyncio.run(_handler(store, runner, clock).sweep(_req(16602)))
    assert runner.started == sorted(HEADS)
    assert _kinds(again.outcomes) == []


def test_sweep_error_for_the_repository_the_node_failed_for_tick_16633() -> None:
    clock = _Clock()
    runner = _Runner(clock, fail=("OmniNode-ai/omniclaude",))
    out = asyncio.run(_handler(_Store(), runner, clock).sweep(_req(16633, workers=1)))
    assert _kinds(out.outcomes) == [
        ("superseded_run_sweep", "error"),
        ("superseded_run_sweep", "skipped"),
    ]
    assert out.outcomes[0].subject == "OmniNode-ai/omniclaude"
    assert out.outcomes[0].detail == "rc=1 reason=boom"
    assert out.outcomes[1].repos == ("OmniNode-ai/omnimarket",)
    assert out.outcomes[1].detail == (
        "stopped after the node failed for OmniNode-ai/omniclaude; 1 not tried"
    )
    assert runner.started == ["OmniNode-ai/omniclaude"]


def test_sweep_budget_defers_the_repositories_it_cannot_reach() -> None:
    clock = _Clock()
    runner = _Runner(clock, cost=8.0)
    store = _Store()
    out = asyncio.run(
        _handler(store, runner, clock).sweep(_req(7, budget_s=10.0, workers=1))
    )
    assert runner.started == ["OmniNode-ai/omniclaude"]
    assert out.outcomes == ()
    memo = store.rows["superseded-sweep"]
    assert (memo["tried"], memo["ok"], memo["deferred"]) == (1, 1, 1)
    # the repository the budget left out goes first next tick
    asyncio.run(_handler(store, runner, clock).sweep(_req(8, budget_s=10.0, workers=1)))
    assert runner.started[1] == "OmniNode-ai/omnimarket"


def test_sweep_tick_reads_the_last_result_once_and_starts_one_sweep() -> None:
    clock = _Clock()
    store = _Store()
    store.rows["superseded-sweep-result"] = {
        "tick": 16599,
        "outcomes": [
            {
                "kind": "superseded_run_sweep",
                "subject": "",
                "outcome": "error",
                "detail": "x",
            }
        ],
    }
    sweeps = _Sweeps()
    handler = _handler(store, _Runner(clock), clock, sweeps=sweeps)
    first = asyncio.run(handler.handle(_req(16600)))
    assert _kinds(first.outcomes) == [("superseded_run_sweep", "error")]
    assert first.outcomes[0].sweep_tick == 16599
    assert first.started is True
    assert "superseded-sweep-result" not in store.rows
    second = asyncio.run(handler.handle(_req(16601)))
    assert second.started is False  # the sweep it started is alive
    assert sweeps.started == [4242]


def test_sweep_runs_across_two_ticks_on_a_runtime_container() -> None:
    """The runtime registers no sweep port: the default sweep task and store carry it."""
    clock = _Clock()
    runner = _Runner(clock, fail=("OmniNode-ai/omniclaude",))
    container = ModelONEXContainer()
    handler = HandlerSupersededRunSweep(container)
    handler._own.update(
        {
            ProtocolSweepRunner: runner,
            ProtocolSweepToken: _Token("t"),
            ProtocolSweepClock: clock,
        }
    )

    async def scenario() -> tuple[Any, Any]:
        first = await handler.handle(_req(16633, workers=1))
        await handler.drain()
        return first, await handler.handle(_req(16634, workers=1))

    first, second = asyncio.run(scenario())
    assert first.started is True
    assert first.outcomes == ()
    assert _kinds(second.outcomes) == [
        ("superseded_run_sweep", "error"),
        ("superseded_run_sweep", "skipped"),
    ]
    assert {r.sweep_tick for r in second.outcomes} == {16633}


def test_sweep_timeout_cut_by_the_budget_is_not_a_node_failure() -> None:
    clock = _Clock()

    class _Timeout(_Runner):
        async def run(
            self, repo: str, timeout_s: float, *, dry_run: bool = False
        ) -> ModelSweepRun:
            return ModelSweepRun(failure="TimeoutError: ", timed_out=True)

    cut = asyncio.run(
        _handler(_Store(), _Timeout(clock), clock).sweep(_req(7, budget_s=10.0))
    )
    assert cut.outcomes == ()
    full = asyncio.run(
        _handler(_Store(), _Timeout(clock), clock).sweep(_req(7, workers=1))
    )
    assert _kinds(full.outcomes)[0] == ("superseded_run_sweep", "error")


def test_workflow_names_the_step_with_its_own_command_topic() -> None:
    wf = yaml.safe_load(
        (
            REPO / "src/omnimarket/contracts/landing_workflow/landing_workflow.v1.yaml"
        ).read_text()
    )
    step = next(
        s for s in wf["steps"] if s["node"] == "node_superseded_run_sweep_effect"
    )
    contract = yaml.safe_load(
        (
            REPO / "src/omnimarket/nodes/node_superseded_run_sweep_effect/contract.yaml"
        ).read_text()
    )
    assert step["command_topic"] == contract["runtime_dispatch"]["command_topic"]
    assert (
        step["command_topic"] != "onex.cmd.omnimarket.superseded-run-sweep-requested.v1"
    )


def test_sweep_step_completed_topic_is_the_declared_terminal_event() -> None:
    contract = yaml.safe_load(
        (
            REPO / "src/omnimarket/nodes/node_superseded_run_sweep_effect/contract.yaml"
        ).read_text()
    )
    topic = "onex.evt.omnimarket.superseded-run-sweep-step-completed.v1"
    assert contract["runtime_dispatch"]["terminal_events"]["success"] == topic
    assert contract["event_bus"]["publish_topics"] == [topic]
