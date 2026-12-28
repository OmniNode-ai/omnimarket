# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reply can reach the bus before the next checkpoint reaches disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_agent_message_client_effect import runtime_agent_wake
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    ModelAgentMessage,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    ModelAgentWakeReport,
    ModelAgentWakeRequest,
)
from tests.cli.agent_message_fakes import make_runtime
from tests.cli.test_agent_wake import FakeTurn, Harness, _config, _message

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("timeout", [False, True], ids=["ack", "timeout"])
def test_restart_after_append_and_checkpoint_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeout: bool
) -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.append(_message(1))
    path = tmp_path / "checkpoint.json"
    runtime_agent_wake.write_state(path, h.state)
    send = h.node.send
    replace = Path.replace

    def append(message: ModelAgentMessage) -> None:
        send(message)
        if timeout:
            raise TimeoutError

    def fail_after_append(source: Path, target: Path) -> Path:
        if target == path and h.answers:
            raise OSError("post-append checkpoint failure")
        return replace(source, target)

    def wake() -> ModelAgentWakeReport:
        # A fresh handler sees only the last successfully replaced file.
        return HandlerAgentWake().handle(
            ModelAgentWakeRequest(
                config=h.config, state=runtime_agent_wake.read_state(path)
            ),
            runtime=make_runtime(h.node),
            turn=h.turn,
            checkpoint=lambda state: runtime_agent_wake.write_state(path, state),
            clock=lambda: h.now,
        )

    with monkeypatch.context() as faults:
        faults.setattr(h.node, "send", append)
        faults.setattr(Path, "replace", fail_after_append)
        with pytest.raises(OSError, match="post-append checkpoint failure"):
            wake()
    assert len(h.turn.prompts) == len(h.answers) == 1

    h.turn.answer = "recomputed"
    interrupted = runtime_agent_wake.read_state(path)
    assert interrupted.unreported_replies == ("id-1",)
    assert "id-1" in interrupted.handled
    report = wake()
    assert len(h.turn.prompts) == len(h.answers) == 1
    assert not report.answered
    assert [(f.message_id, f.cause) for f in report.failed] == [
        ("id-1", "send_outcome_unknown")
    ]

    recovered = runtime_agent_wake.read_state(path)
    assert "unreported_replies" not in recovered.model_dump()
    assert h.answers[0].stable_id
    h.node.topic.append(_message(2))
    later = wake()
    assert later.answered == ("id-2",)
    assert not later.failed
    assert len(h.answers) == len(h.turn.prompts) == 2
    assert h.answers[1].stable_id != h.answers[0].stable_id


def test_runtime_reports_unknown_before_any_later_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "checkpoint.json"
    h = Harness(_config(state_file=str(path)), FakeTurn())
    h.node.topic.extend([_message(1), _message(2)])
    reserved = h.state.model_copy(
        update={
            "handled": {"id-1": h.node.topic[0].sent_at},
            "unreported_replies": ("id-1",),
        }
    )
    runtime_agent_wake.write_state(path, reserved)
    monkeypatch.setattr(
        runtime_agent_wake, "bus_runtime", lambda _: make_runtime(h.node)
    )
    monkeypatch.setattr(
        runtime_agent_wake, "AgentTurnSocket", lambda *_args, **_kwargs: h.turn
    )

    def crash(line: dict[str, object]) -> None:
        raise OSError("interrupted reporting")

    def run() -> ModelAgentWakeReport:
        return runtime_agent_wake.run_pass(
            h.config, handler=HandlerAgentWake(), workspace_root=None
        )

    with monkeypatch.context() as faults:
        faults.setattr(runtime_agent_wake, "_log", crash)
        with pytest.raises(OSError, match="interrupted reporting"):
            run()
    assert runtime_agent_wake.read_state(path) == reserved
    assert not h.turn.prompts
    assert run().answered == ("id-2",)
    assert json.loads(capsys.readouterr().out) == {
        "failed": [{"message_id": "id-1", "cause": "send_outcome_unknown"}]
    }
    assert not run().answered
    assert not capsys.readouterr().out
    assert len(h.turn.prompts) == len(h.answers) == 1


def test_duplicate_in_one_read_is_not_a_second_turn() -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.extend([_message(1), _message(1)])
    report = h.run()
    assert report.answered == ("id-1",)
    assert len(h.turn.prompts) == len(h.answers) == 1
