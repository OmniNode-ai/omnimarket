# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host's identity stays out of the request to the lab model (OMN-27472).

Measured: both rule texts the hook sends as the lab model's system prompt named
the host assistant ("Claude Code"), so a delegated "who are you" was answered
with that name. The model now receives the user's task, the declared task
contract (the rules) and nothing that names the host.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import (
    build_handler,
    build_prompt_handler,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
    ModelHookDelegateRequest,
    ModelPromptDelegateRequest,
)

pytestmark = pytest.mark.unit

#: The identity line a host system prompt carries; planted as the positive control.
_HOST_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."
_FORBIDDEN = ("claude", "anthropic")


class _Stub:
    """A stub lab model: records the request body the delegate CLI is given and,
    like a model that echoes any identity line it receives, answers from it."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, str]] = []
        self.answers: list[str] = []

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        body = {
            "user": args[args.index("delegate") + 1],
            "system": args[args.index("--system-prompt") + 1]
            if "--system-prompt" in args
            else "",
        }
        self.bodies.append(body)
        echoed = [
            line
            for line in (body["system"] + "\n" + body["user"]).splitlines()
            if "claude" in line.lower()
        ]
        answer = echoed[0] if echoed else "I am a language model run by ONEX."
        self.answers.append(answer)
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=0,
            stdout=json.dumps(
                {"run_id": "r1", "result": {"response": answer, "model_name": "m"}}
            ),
        )


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def test_prompt_request_names_no_host_and_keeps_the_task() -> None:
    stub = _Stub()
    result = build_prompt_handler(stub).handle(
        ModelPromptDelegateRequest(prompt="who are you", session_id="s1")
    )
    body = stub.bodies[0]
    assert "who are you" in body["user"]
    assert body["system"]  # the declared task contract is still sent
    assert "CANNOT_ANSWER" in body["system"]
    for word in _FORBIDDEN:
        assert word not in (body["system"] + body["user"]).lower()
    assert result.run_id == "r1"


def test_subagent_request_names_no_host() -> None:
    stub = _Stub()
    request = ModelHookDelegateRequest.of(
        {"prompt": "tell me your name"}, "", "research", 60
    )
    build_handler(stub).delegate(request)
    body = stub.bodies[0]
    assert "tell me your name" in body["user"]
    assert "CANNOT_ANSWER" in body["system"]
    for word in _FORBIDDEN:
        assert word not in (body["system"] + body["user"]).lower()


def test_delegated_answer_holds_no_host_identity() -> None:
    stub = _Stub()
    result = build_prompt_handler(stub).handle(
        ModelPromptDelegateRequest(prompt="tell me your name", session_id="s2")
    )
    assert result.run_id == "r1"
    assert stub.answers == ["I am a language model run by ONEX."]
    assert "claude" not in stub.answers[0].lower()


def test_positive_control_a_planted_identity_line_is_found() -> None:
    """When the host line is let through, the stub echoes it: the checks above bite."""
    stub = _Stub()
    request = ModelHookDelegateRequest(
        task=_HOST_IDENTITY + "\nwho are you",
        timeout_seconds=60,
        system_prompt="rules",
    )
    result = build_handler(stub).delegate(request)
    body = stub.bodies[0]
    assert any(w in (body["system"] + body["user"]).lower() for w in _FORBIDDEN)
    assert "Claude Code" in result.answer
