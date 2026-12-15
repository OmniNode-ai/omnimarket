# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime poller: admission, hand-off to the local inference node, receipt naming the model."""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_gateway_command_door_effect.delegation_step import (
    ModelDelegationStep,
    ModelDelegationStepAnswer,
)
from omnimarket.nodes.node_gateway_command_door_effect.runtime_poller import (
    RuntimePoller,
)


class FakeTransport:
    def __init__(self, command: dict[str, Any] | None) -> None:
        self.command = command
        self.posts: list[dict[str, Any]] = []

    def request(
        self, method: str, path: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any] | None]:
        if method == "GET":
            return (200, self.command) if self.command else (204, None)
        assert body is not None
        self.posts.append(body)
        return 202, {}


class FakeDelegation:
    """The runtime's own delegation call: one step in, one answer naming the model out."""

    def __init__(self) -> None:
        self.calls: list[ModelDelegationStep] = []

    def call(
        self, step: ModelDelegationStep, *, tenant_id: str, correlation_id: str | None
    ) -> ModelDelegationStepAnswer:
        self.calls.append(step)
        return ModelDelegationStepAnswer(
            answer="pong",
            model="Qwen4-35B-A3B",
            backend_id="local-coder",
            finish_reason="completed",
            prompt_tokens=3,
            completion_tokens=1,
            cost_usd=0.0,
            latency_ms=12,
        )


def command(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "command_id": "c1",
        "kind": "delegation-request",
        "correlation_id": "corr",
        "tenant_id": "T1",
        "target_runtime_id": "rt-1",
        "origin_subject": "s",
        "delivery_count": 1,
        "payload": {"prompt": "ping", "task_type": "reasoning"},
    }
    base.update(over)
    return base


def poller(t: FakeTransport, i: FakeDelegation) -> RuntimePoller:
    return RuntimePoller(
        transport=t, delegation=i, runtime_id="rt-1", tenant_id="T1", wait_s=0
    )


def test_answers_with_a_receipt_naming_the_model() -> None:
    t, i = FakeTransport(command()), FakeDelegation()
    assert poller(t, i).poll_once().state == "answered"
    post = t.posts[0]
    assert post["status"] == "ok"
    assert post["answer"] == "pong"
    assert post["receipt"]["answering_model"] == "Qwen4-35B-A3B"
    assert post["receipt"]["finish_reason"] == "completed"
    assert post["receipt"]["backend_id"] == "local-coder"
    assert post["receipt"]["correlation_id"] == "corr"


def test_idle_when_nothing_is_pulled() -> None:
    t, i = FakeTransport(None), FakeDelegation()
    assert poller(t, i).poll_once().state == "idle"
    assert t.posts == []
    assert i.calls == []


def test_foreign_tenant_or_runtime_is_refused_before_inference() -> None:
    foreign = {"tenant_id": "T2", "prompt": "x", "task_type": "reasoning"}
    for over, reason in (
        ({"tenant_id": "T2"}, "tenant-mismatch"),
        ({"target_runtime_id": "rt-9"}, "runtime-mismatch"),
        ({"payload": foreign}, "tenant-mismatch"),
        ({"kind": "shell"}, "kind-not-allowed"),
    ):
        t, i = FakeTransport(command(**over)), FakeDelegation()
        out = poller(t, i).poll_once()
        assert (out.state, out.reason) == ("refused", reason)
        assert i.calls == []
        assert t.posts[0]["status"] == "refused"


def test_a_payload_without_a_prompt_is_refused_before_delegation() -> None:
    t, i = (
        FakeTransport(
            command(payload={"messages": [{"role": "user", "content": "x"}]})
        ),
        FakeDelegation(),
    )
    out = poller(t, i).poll_once()
    assert (out.state, out.reason) == ("refused", "payload-invalid")
    assert i.calls == []
