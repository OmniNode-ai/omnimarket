# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_gateway_command_door_effect: the contract the runtime discovers, then send, pull, answer, read.

Uses the real contract.yaml, the real lab JWKS verifier, the real door app and the real runtime poller; only the
local inference node and the HTTP hop (an in-process call into the door) are doubles.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from omnibase_infra.runtime.auto_wiring import (
    discover_contracts_from_paths,
    filter_manifest_for_runtime_profile,
)

from omnimarket.nodes.node_gateway_command_door_effect import asgi
from omnimarket.nodes.node_gateway_command_door_effect.delegation_step import (
    ModelDelegationStep,
    ModelDelegationStepAnswer,
)
from omnimarket.nodes.node_gateway_command_door_effect.runtime_poller import (
    RuntimePoller,
)
from tests.nodes.node_gateway_command_door_effect.fakes import (
    T1,
    T2,
    call,
    make_app,
    mint,
    step,
)

CONTRACT = Path(asgi.__file__).with_name("contract.yaml")


class DoorTransport:
    """The poller's HTTP hop, answered in-process by the door under one tenant's token."""

    def __init__(
        self, app: asgi.CommandDoorApp, token: str, loop: asyncio.AbstractEventLoop
    ) -> None:
        self._app, self._token, self._loop = app, token, loop

    def request(
        self, method: str, path: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any] | None]:
        route, _, query = path.partition("?")
        fut = asyncio.run_coroutine_threadsafe(
            call(
                self._app,
                method,
                route,
                token=self._token,
                body=body,
                query=query,
            ),
            self._loop,
        )
        result = fut.result(timeout)
        return result.status, result.body


class Qwen:
    """The runtime's own delegation call, answering from the lab Qwen."""

    def __init__(self) -> None:
        self.seen: list[ModelDelegationStep] = []

    def call(
        self, step: ModelDelegationStep, *, tenant_id: str, correlation_id: str | None
    ) -> ModelDelegationStepAnswer:
        self.seen.append(step)
        return ModelDelegationStepAnswer(
            answer="pong",
            model="Qwen4-35B-A3B",
            backend_id="local-coder",
            finish_reason="completed",
            prompt_tokens=5,
            completion_tokens=1,
            cost_usd=0.0,
            latency_ms=7,
        )


def test_golden_chain_command_door_contract_is_discovered_for_the_effects_profile() -> (
    None
):
    manifest = discover_contracts_from_paths([CONTRACT])
    assert manifest.total_errors == 0
    assert manifest.total_discovered == 1
    effects = filter_manifest_for_runtime_profile(manifest, "effects")
    assert [c.name for c in effects.manifest.contracts] == [
        "node_gateway_command_door_effect"
    ]


async def test_golden_chain_command_door_send_to_answer_with_receipt() -> None:
    app = make_app(max_wait_s=3)
    loop = asyncio.get_running_loop()
    inference = Qwen()
    poller = RuntimePoller(
        transport=DoorTransport(app, mint(T1, "a"), loop),
        delegation=inference,
        runtime_id="rt-1",
        tenant_id=T1,
        wait_s=2,
    )
    sent = await call(
        app, "POST", "/send", token=mint(T1, "a"), body=step("rt-1", max_tokens=64)
    )
    assert sent.status == 202
    assert sent.body is not None
    outcome = await asyncio.to_thread(poller.poll_once)
    assert outcome.state == "answered"
    read = await call(
        app,
        "GET",
        "/result",
        token=mint(T1, "a"),
        query=f"command_id={sent.body['command_id']}",
    )
    assert read.body is not None
    assert read.body["state"] == "done"
    assert read.body["answer"] == "pong"
    receipt = read.body["receipt"]
    assert receipt["answering_model"] == "Qwen4-35B-A3B"
    assert receipt["tenant_id"] == T1
    assert receipt["correlation_id"] == sent.body["correlation_id"]
    assert "base_url" not in json.dumps(read.body)


async def test_golden_chain_command_door_other_tenants_runtime_gets_nothing() -> None:
    app = make_app()
    loop = asyncio.get_running_loop()
    inference = Qwen()
    thief = RuntimePoller(
        transport=DoorTransport(app, mint(T2, "b"), loop),
        delegation=inference,
        runtime_id="rt-1",
        tenant_id=T2,
        wait_s=0,
    )
    await call(app, "POST", "/send", token=mint(T1, "a"), body=step("rt-1"))
    assert (await asyncio.to_thread(thief.poll_once)).state == "idle"
    assert inference.seen == []
