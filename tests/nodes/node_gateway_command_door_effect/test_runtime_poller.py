# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime poller: admission, hand-off to the local inference node, receipt naming the model."""

from __future__ import annotations

from typing import Any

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


class FakeInference:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def complete(
        self, messages: list[dict[str, Any]], max_tokens: int
    ) -> dict[str, Any]:
        self.calls.append(messages)
        return {
            "answer": "pong",
            "model": "Qwen4-35B-A3B",
            "finish_reason": "stop",
            "prompt_tokens": 3,
            "completion_tokens": 1,
        }


def command(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "command_id": "c1",
        "kind": "delegation-request",
        "correlation_id": "corr",
        "tenant_id": "T1",
        "target_runtime_id": "rt-1",
        "origin_subject": "s",
        "delivery_count": 1,
        "payload": {"messages": [{"role": "user", "content": "ping"}]},
    }
    base.update(over)
    return base


def poller(t: FakeTransport, i: FakeInference) -> RuntimePoller:
    return RuntimePoller(
        transport=t, inference=i, runtime_id="rt-1", tenant_id="T1", wait_s=0
    )


def test_answers_with_a_receipt_naming_the_model() -> None:
    t, i = FakeTransport(command()), FakeInference()
    assert poller(t, i).poll_once().state == "answered"
    post = t.posts[0]
    assert post["status"] == "ok"
    assert post["answer"] == "pong"
    assert post["receipt"]["answering_model"] == "Qwen4-35B-A3B"
    assert post["receipt"]["finish_reason"] == "stop"
    assert post["receipt"]["correlation_id"] == "corr"


def test_idle_when_nothing_is_pulled() -> None:
    t, i = FakeTransport(None), FakeInference()
    assert poller(t, i).poll_once().state == "idle"
    assert t.posts == []
    assert i.calls == []


def test_foreign_tenant_or_runtime_is_refused_before_inference() -> None:
    foreign = {"tenant_id": "T2", "messages": [{"role": "user", "content": "x"}]}
    for over, reason in (
        ({"tenant_id": "T2"}, "tenant-mismatch"),
        ({"target_runtime_id": "rt-9"}, "runtime-mismatch"),
        ({"payload": foreign}, "tenant-mismatch"),
        ({"kind": "shell"}, "kind-not-allowed"),
    ):
        t, i = FakeTransport(command(**over)), FakeInference()
        out = poller(t, i).poll_once()
        assert (out.state, out.reason) == ("refused", reason)
        assert i.calls == []
        assert t.posts[0]["status"] == "refused"
