# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26043: a delegated call counts the inference POSTs it sent and names its file tools.

THE MEASURED DEFECT. The C14 customer-local routing check (the hourly run of
2026-12-18T14:36Z) saw ONE recorded rung and TWO inference POSTs to the private
model server, and failed row 1 ("a call happened that the ladder does not account
for"). Its reds count 2, 5 and 7 POSTs for the one rung. Reproduced on the same
pinned install (omnimarket 0.4.354) behind a request-recording proxy, with
``onex delegate "explain what a calendar app needs" --task-type document``: most
runs sent 1 POST, and the runs that sent more were every one the read-only
file-tool loop (OMN-19998, omnimarket#7220, first released in 0.4.342): a
response with ``tool_calls`` for ``list_dir``, the call answers it, and the next
POST carries the tool result. One such run sent 7 POSTs (six tool rounds, then
the seventh with the tools withdrawn at the call limit). Which runs call a tool is
the model's choice, so a pass (1 POST) and a red (2 to 7) alternate on one install.

THE GAP. The loop records each tool call on the call result and writes it as a
run-step line in the local store, but the attempt that reaches the receipt
carries neither the calls nor how many POSTs the attempt sent, so a reader of
the receipt cannot tell a legitimate tool round from an unrecorded call.

This is step 1 of the OMN-18868 consumer-first delivery: the producer counts and
emits ``inference_posts`` and ``file_tool_calls`` on the attempt, and the wire
model accepts and drops them until omniclaude's pin carries this consumer.

Exemplar: tests/test_omn19998_read_only_file_tools.py (the same effect handler,
driven through a faked ``transport.post_chat_completion``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.wire import model_delegate_skill_response
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _attempt_records,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    file_tool_attempt_fields,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)

pytestmark = pytest.mark.unit

_URL = "http://lab.invalid/v1/chat/completions"


def _request(root: Path | None) -> ModelLlmDelegationCallRequest:
    return ModelLlmDelegationCallRequest(
        request_id="r1",
        correlation_id="c1",
        causation_id="c1",
        model_id="inkling-2-mini",
        endpoint_ref=_URL,
        prompt="explain what a calendar app needs",
        prompt_hash="h",
        timeout_seconds=30.0,
        file_tools_root=None if root is None else str(root),
    )


def _body(message: dict[str, Any], finish: str = "stop") -> Any:
    return transport.ModelTransportResponse(
        status_code=200,
        json_body={
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        },
        latency_ms=1,
    )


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


def _ask(monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def post(*, payload: dict[str, Any], **_: Any) -> Any:
        sent.append(json.loads(json.dumps(payload)))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
    return sent


class TestTheCallCountsItsPosts:
    def test_a_direct_answer_is_one_post(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        sent = _ask(monkeypatch, [_body({"role": "assistant", "content": "answer"})])
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert result.success
        assert result.inference_posts == 1 == len(sent)

    def test_the_recorded_c14_shape_one_tool_round_is_two_posts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The 14:36Z run: one rung, two POSTs, the second after ``list_dir``."""
        sent = _ask(
            monkeypatch,
            [
                _body(_tool_call("list_dir", {"path": "."}), "tool_calls"),
                _body({"role": "assistant", "content": "# A calendar app"}),
            ],
        )
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert result.success
        assert result.inference_posts == 2 == len(sent)
        assert [c["name"] for c in result.file_tool_calls] == ["list_dir"]

    def test_several_tool_rounds_are_counted_by_posts_not_by_calls(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Two calls in one round are one extra POST; the count is POSTs."""
        (tmp_path / "a.txt").write_text("a")
        two_calls = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "list_dir",
                        "arguments": json.dumps({"path": "."}),
                    },
                },
                {
                    "id": "c2",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": "a.txt"}),
                    },
                },
            ],
        }
        sent = _ask(
            monkeypatch,
            [
                _body(two_calls, "tool_calls"),
                _body(_tool_call("list_dir", {"path": "."}), "tool_calls"),
                _body({"role": "assistant", "content": "done"}),
            ],
        )
        result = effect.HandlerLlmDelegationCall()(_request(tmp_path))
        assert len(result.file_tool_calls) == 3
        assert result.inference_posts == 3 == len(sent)

    def test_a_refused_tools_field_is_a_second_post(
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
        assert result.inference_posts == 2 == len(sent)

    def test_no_root_sends_one_post_and_names_no_tool(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent = _ask(monkeypatch, [_body({"role": "assistant", "content": "hi"})])
        result = effect.HandlerLlmDelegationCall()(_request(None))
        assert result.inference_posts == 1 == len(sent)
        assert result.file_tool_calls == ()


class TestTheAttemptCarriesThem:
    def test_the_attempt_fields_name_the_posts_and_each_call(self) -> None:
        result = ModelLlmDelegationCallResult(
            request_id="r",
            success=True,
            inference_posts=3,
            file_tool_calls=(
                {"name": "list_dir", "arguments": {"path": "."}, "ok": True},
                {
                    "name": "read_file",
                    "arguments": {"path": "/etc/passwd"},
                    "ok": False,
                    "error": "path is outside the working folder",
                },
            ),
        )
        assert file_tool_attempt_fields(result) == {
            "inference_posts": 3,
            "file_tool_calls": [
                {"name": "list_dir", "path": ".", "ok": True, "error": None},
                {
                    "name": "read_file",
                    "path": "/etc/passwd",
                    "ok": False,
                    "error": "path is outside the working folder",
                },
            ],
        }

    def test_a_call_that_sent_no_post_adds_no_key(self) -> None:
        """A failure result never reached the loop: no count, not a zero."""
        result = ModelLlmDelegationCallResult(request_id="r", success=False)
        assert file_tool_attempt_fields(result) == {}

    def test_a_direct_answer_names_no_tool_call(self) -> None:
        """One POST and no tool call: the key is present and the list is empty."""
        result = ModelLlmDelegationCallResult(
            request_id="r",
            success=True,
            inference_posts=1,
            file_tool_calls=(),
        )
        fields = file_tool_attempt_fields(result)
        assert fields["inference_posts"] == 1
        assert fields["file_tool_calls"] == []


class TestTheWireAcceptsThem:
    _ATTEMPT = {
        "tier": "local",
        "backend_id": "local-heavy-reasoning",
        "model_id": "m-1",
        "quality_gate_passed": True,
    }

    def test_both_keys_are_declared_after_consumer_first_step_one(self) -> None:
        forthcoming = model_delegate_skill_response._FORTHCOMING_ATTEMPT_KEYS
        assert not {"inference_posts", "file_tool_calls"} & forthcoming

    def test_a_ladder_carrying_them_still_builds_its_terminal(self) -> None:
        records = _attempt_records(
            {
                "correlation_id": "6b0f8f3e-5c2d-4b8e-9a52-0d2b8f4f3c11",
                "attempts": [
                    self._ATTEMPT
                    | {
                        "inference_posts": 2,
                        "file_tool_calls": [
                            {"name": "list_dir", "path": ".", "ok": True, "error": None}
                        ],
                    }
                ],
            }
        )
        assert len(records) == 1
        assert records[0].backend_id == "local-heavy-reasoning"

    def test_the_receipt_attempt_carries_what_the_rung_sent(self) -> None:
        """Run 51916433801 (omnimarket 0.4.363): both fields declared, neither filled."""
        calls = [{"name": "list_dir", "path": ".", "ok": True, "error": None}]
        [record] = _attempt_records(
            {
                "attempts": [
                    self._ATTEMPT | {"inference_posts": 2, "file_tool_calls": calls}
                ]
            }
        )
        assert record.inference_posts == 2
        assert record.file_tool_calls == calls

    def test_an_unmeasured_rung_adds_neither_key_to_the_receipt(self) -> None:
        [record] = _attempt_records({"attempts": [self._ATTEMPT]})
        assert not {"inference_posts", "file_tool_calls"} & set(
            record.model_dump(mode="json")
        )

    def test_a_malformed_count_never_loses_the_terminal(self) -> None:
        [record] = _attempt_records(
            {
                "attempts": [
                    self._ATTEMPT | {"inference_posts": -1, "file_tool_calls": "x"}
                ]
            }
        )
        assert record.inference_posts is None
        assert record.file_tool_calls is None
