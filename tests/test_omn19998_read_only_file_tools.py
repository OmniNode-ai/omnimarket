# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: a read-only file tool offered to the delegated model.

Exemplar: tests/test_omn20910_native_messages_protocol.py (the same effect
handler driven through a faked ``transport.post_chat_completion``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_read_only_file_tools import (
    ReadOnlyFileTools,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def tools(tmp_path: Path) -> ReadOnlyFileTools:
    (tmp_path / "README.md").write_text("# Hello\nworld\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("a")
    return ReadOnlyFileTools(tmp_path, max_file_bytes=1000, max_entries=3, max_calls=4)


class TestTools:
    def test_lists_and_reads_inside_the_root(self, tools: ReadOnlyFileTools) -> None:
        listing = tools.call("list_dir", {"path": "."})
        assert listing["ok"]
        assert "README.md" in listing["result"]
        read = tools.call("read_file", {"path": "README.md"})
        assert read["ok"]
        assert read["result"] == "# Hello\nworld\n"

    def test_refuses_absolute_path_outside(
        self, tools: ReadOnlyFileTools, tmp_path: Path
    ) -> None:
        outside = tmp_path.parent / "outside.txt"
        outside.write_text("secret")
        assert not tools.call("read_file", {"path": str(outside)})["ok"]

    def test_refuses_dotdot_escape(self, tools: ReadOnlyFileTools) -> None:
        assert not tools.call("read_file", {"path": "../outside.txt"})["ok"]
        assert not tools.call("list_dir", {"path": "sub/../.."})["ok"]

    def test_refuses_symlink_out(
        self, tools: ReadOnlyFileTools, tmp_path: Path
    ) -> None:
        target = tmp_path.parent / "linked.txt"
        target.write_text("secret")
        (tmp_path / "link.txt").symlink_to(target)
        assert not tools.call("read_file", {"path": "link.txt"})["ok"]

    def test_refuses_binary_and_oversize(
        self, tools: ReadOnlyFileTools, tmp_path: Path
    ) -> None:
        (tmp_path / "b.bin").write_bytes(b"\x00\x01\x02")
        (tmp_path / "big.txt").write_text("x" * 1001)
        assert not tools.call("read_file", {"path": "b.bin"})["ok"]
        assert not tools.call("read_file", {"path": "big.txt"})["ok"]

    def test_listing_is_capped(self, tools: ReadOnlyFileTools, tmp_path: Path) -> None:
        for n in range(10):
            (tmp_path / f"f{n}").write_text("x")
        listing = tools.call("list_dir", {"path": "."})
        assert len(listing["result"].splitlines()) <= 4  # 3 entries + a marker

    def test_unknown_tool_and_bad_arguments_are_refused(
        self, tools: ReadOnlyFileTools
    ) -> None:
        assert not tools.call("write_file", {"path": "x"})["ok"]
        assert not tools.call("read_file", {})["ok"]


_URL = "http://lab.invalid/v1/chat/completions"


def _request(root: Path | None) -> ModelLlmDelegationCallRequest:
    return ModelLlmDelegationCallRequest(
        request_id="r1",
        correlation_id="c1",
        causation_id="c1",
        model_id="inkling-2-mini",
        endpoint_ref=_URL,
        prompt="read README.md in this folder and summarize it",
        prompt_hash="h",
        timeout_seconds=30.0,
        file_tools_root=None if root is None else str(root),
    )


def _body(message: dict[str, Any]) -> transport.ModelTransportResponse:
    return transport.ModelTransportResponse(
        status_code=200,
        json_body={
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        },
        latency_ms=1,
    )


def _ask(monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def post(*, payload: dict[str, Any], **_: Any) -> transport.ModelTransportResponse:
        sent.append(json.loads(json.dumps(payload)))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply  # type: ignore[no-any-return]

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
    return sent


def _tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


class TestLoop:
    def test_model_reads_a_file_and_the_receipt_names_the_call(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "README.md").write_text("# Hello\n")
        sent = _ask(
            monkeypatch,
            [
                _body(_tool_call("read_file", {"path": "README.md"})),
                _body({"role": "assistant", "content": "It says Hello."}),
            ],
        )
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert result.success
        assert result.content == "It says Hello."
        assert {t["function"]["name"] for t in sent[0]["tools"]} == {
            "list_dir",
            "read_file",
        }
        tool_msg = sent[1]["messages"][-1]
        assert tool_msg["role"] == "tool"
        assert "# Hello" in tool_msg["content"]
        assert [c["name"] for c in result.file_tool_calls] == ["read_file"]
        assert result.file_tool_calls[0]["ok"] is True

    def test_no_root_sends_no_tools(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = _ask(monkeypatch, [_body({"role": "assistant", "content": "hi"})])
        result = effect.HandlerLlmDelegationCall()(_request(None))
        assert result.success
        assert "tools" not in sent[0]
        assert result.file_tool_calls == ()

    def test_model_without_tool_support_still_answers_in_text(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        refusal = httpx.HTTPStatusError(
            "400",
            request=httpx.Request("POST", _URL),
            response=httpx.Response(400, text="tools unsupported"),
        )
        sent = _ask(
            monkeypatch,
            [refusal, _body({"role": "assistant", "content": "plain answer"})],
        )
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert result.success
        assert result.content == "plain answer"
        assert "tools" in sent[0]
        assert "tools" not in sent[1]

    def test_call_count_is_bounded(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "README.md").write_text("x")
        loop = [
            _body(_tool_call("read_file", {"path": "README.md"})) for _ in range(20)
        ]
        sent = _ask(
            monkeypatch, [*loop, _body({"role": "assistant", "content": "done"})]
        )
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert len(result.file_tool_calls) <= 8
        assert len(sent) <= 10


class TestReceipt:
    def test_run_step_reason_names_each_call(self) -> None:
        from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
            file_tool_calls_summary,
        )
        from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
            ModelLlmDelegationCallResult,
        )

        result = ModelLlmDelegationCallResult(
            request_id="r",
            success=True,
            file_tool_calls=(
                {"name": "read_file", "arguments": {"path": "README.md"}, "ok": True},
                {
                    "name": "read_file",
                    "arguments": {"path": "/etc/passwd"},
                    "ok": False,
                    "error": "path is outside the working folder",
                },
            ),
        )
        text = file_tool_calls_summary(result)
        assert text is not None
        assert "read_file(README.md) ok" in text
        assert "read_file(/etc/passwd) refused" in text

    def test_attempt_record_carries_the_calls(self) -> None:
        from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
            handler_delegate_skill,
        )

        call = {"name": "read_file", "arguments": {"path": "README.md"}, "ok": True}
        facts = handler_delegate_skill._provider_facts({"file_tool_calls": [call]})
        assert facts["file_tool_calls"] == (call,)
        assert handler_delegate_skill._provider_facts({})["file_tool_calls"] == ()
