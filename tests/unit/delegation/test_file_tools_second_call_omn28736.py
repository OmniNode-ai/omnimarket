# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: with the file tools on, a refused key, model or balance is asked once."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers import answer_parts
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.read_only_file_tools import (
    ReadOnlyFileTools,
    run_tool_loop,
)
from tests.test_omn20157_byok_model_discovery_and_typed_refusals import SUCCESSOR_URL
from tests.unit.delegation.test_customer_model_list_local_omn28736 import (
    FIRST,
    SECOND,
    THIRD,
    _on_the_key,
    _run,
)

pytestmark = pytest.mark.unit

MODEL = "vendor/first-tool-use:free"
BAD_KEY = {"message": "API key not valid. Please pass a valid API key."}
NO_CREDIT = {"message": "You are out of credits"}
UNKNOWN = {"message": "Unknown Model", "code": "1211"}
GOOGLE_NOT_FOUND = {
    "message": "models/first is not found for API version v1beta, or is not supported "
    "for generateContent. Call ListModels to see the list of available models."
}
NO_TOOLS_HERE = {"message": "No endpoints found that support tool use"}


@pytest.fixture(autouse=True)
def _no_health_check_of_a_real_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every host counts as reachable without a question, except the next house rung."""
    monkeypatch.setattr(
        effect, "_is_endpoint_healthy", lambda url: url != SUCCESSOR_URL
    )


@pytest.mark.parametrize(
    ("status", "error", "calls"),
    [
        (400, BAD_KEY, 1),
        (400, UNKNOWN, 1),
        (400, NO_CREDIT, 1),
        (404, GOOGLE_NOT_FOUND, 1),
        (404, {}, 1),
        (404, {"message": f"The model `{MODEL.partition(':')[0]}` does not exist"}, 1),
        (404, {"message": "The model 'First-Tool-Use' does not exist"}, 1),
        (404, {"message": f"The model `{MODEL}` does not exist"}, 1),
        (400, {"message": "vendor/first is not a valid model ID"}, 1),
        (400, {"message": "Model Not Exist"}, 1),
        (400, {"message": "Invalid model: first"}, 1),
        (422, UNKNOWN, 1),
        (422, BAD_KEY, 1),
        (422, NO_CREDIT, 1),
        # It may be the tools field that the server refuses, so it is asked without it.
        (400, {"message": "This model does not support this parameter."}, 2),
        (400, {"message": "This model does not support tools"}, 2),
        (400, {"message": "tools is not supported"}, 2),
        (400, {"message": "Bad request"}, 2),
        (422, {"message": "Extra inputs are not permitted"}, 2),
        (404, NO_TOOLS_HERE, 2),
        (404, {"message": "No endpoints support the provided 'tool_choice' value"}, 2),
        (404, {"message": f"{MODEL} does not support function calling"}, 2),
    ],
    ids=[
        "key",
        "model with a 400",
        "balance",
        "model with a 404",
        "404 without a reason",
        "404 for a model with tool in its name",
        "404 with the short name",
        "404 with the whole name",
        "not a valid model",
        "model not exist",
        "invalid model",
        "model with a 422",
        "key with a 422",
        "balance with a 422",
        "another field with a 400",
        "no tools with a 400",
        "tools with a 400",
        "plain 400",
        "422",
        "tools with a 404",
        "tool choice with a 404",
        "function calling with a 404",
    ],
)
def test_only_an_answer_that_the_tools_can_cause_is_asked_again(
    tmp_path: Path, status: int, error: dict[str, Any], calls: int
) -> None:
    sent: list[dict[str, Any]] = []

    def post(payload: dict[str, Any]) -> None:
        sent.append(payload)
        request = httpx.Request("POST", "https://provider.example/v1/chat/completions")
        answer = httpx.Response(
            status, text=json.dumps({"error": error}), request=request
        )
        answer.raise_for_status()

    with pytest.raises(httpx.HTTPStatusError):
        run_tool_loop(
            post, {"model": MODEL, "messages": []}, ReadOnlyFileTools(tmp_path)
        )

    assert ["tools" in payload for payload in sent] == [True, False][:calls]


async def test_a_local_task_asks_each_model_not_offered_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(
        monkeypatch,
        tmp_path,
        [(404, {"error": GOOGLE_NOT_FOUND}), (400, {"error": UNKNOWN}), 200, 200, 200],
        file_tools_root=tmp_path,
    )

    assert _on_the_key(provider)[:3] == [FIRST, SECOND, THIRD]
    assert [a.model_id for a in response.attempts][:3] == [FIRST, SECOND, THIRD]


@pytest.mark.parametrize("error", [BAD_KEY, NO_CREDIT], ids=["key", "balance"])
async def test_a_local_task_ends_after_one_call_on_a_refused_key_or_empty_balance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: dict[str, Any]
) -> None:
    response, provider = await _run(
        monkeypatch, tmp_path, [(400, {"error": error})], file_tools_root=tmp_path
    )

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST]


async def test_a_local_task_still_gets_the_answer_of_a_model_without_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(
        monkeypatch,
        tmp_path,
        [(404, {"error": NO_TOOLS_HERE}), 200, 200, 200],
        file_tools_root=tmp_path,
    )

    assert _on_the_key(provider)[:2] == [FIRST, FIRST]
    assert response.attempts[0].model_id == FIRST
    assert response.attempts[0].failure_class != "provider_model_not_found"


#: What a server refuses, and the calls that a listener then sees: (in parts, with tools).
PARTS, WHOLE, TOOLS, PLAIN = True, False, True, False


@contextmanager
def _server(
    status: int, error: dict[str, Any], *, answers: tuple[bool, bool] | None
) -> Iterator[tuple[str, list[tuple[bool, bool]]]]:
    """A real server that refuses every call but one of the form ``answers``."""
    calls: list[tuple[bool, bool]] = []

    class Answering(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            form = (bool(asked.get("stream")), "tools" in asked)
            calls.append(form)
            good = form == answers
            message = {"role": "assistant", "content": "It adds."}
            body: dict[str, Any] = {
                "model": asked["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }
            said = json.dumps(body if good else {"error": error}).encode()
            self.send_response(200 if good else status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def log_message(self, format: str, *args: Any) -> None:
            """Nothing to the screen."""

    server = HTTPServer(("127.0.0.1", 0), Answering)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", calls
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("tools", [True, False], ids=["tools", "no tools"])
@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, BAD_KEY),
        (400, NO_CREDIT),
        (400, UNKNOWN),
        (404, GOOGLE_NOT_FOUND),
        (404, {}),
        # "stream" inside another word does not speak of the parts.
        (404, {"message": "upstream: model first not found"}),
        (400, {"message": "Unknown model (upstream provider refused)"}),
        (404, {"message": "models/first is not supported for streamGenerateContent"}),
    ],
    ids=[
        "key",
        "balance",
        "model with a 400",
        "model with a 404",
        "404, no reason",
        "upstream with a 404",
        "upstream with a 400",
        "the name of a method",
    ],
)
def test_a_refusal_ends_after_one_call_when_someone_watches_the_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: int,
    error: dict[str, Any],
    tools: bool,
) -> None:
    """The onex TUI shows the answer while it is written, so the call asks for parts."""
    with _server(status, error, answers=None) as (url, calls):
        result = _watched(monkeypatch, url, tmp_path if tools else None)

    assert not result.success
    assert calls == [(PARTS, tools)]


@pytest.mark.parametrize(
    ("status", "error", "answers", "calls"),
    [
        (404, NO_TOOLS_HERE, (PARTS, PLAIN), [(PARTS, TOOLS), (PARTS, PLAIN)]),
        (
            400,
            {"message": "tools is not supported"},
            (WHOLE, PLAIN),
            [(PARTS, TOOLS), (WHOLE, TOOLS), (WHOLE, PLAIN)],
        ),
        (
            400,
            {"message": "`stream_options` is unknown"},
            (WHOLE, TOOLS),
            [(PARTS, TOOLS), (WHOLE, TOOLS)],
        ),
        (
            404,
            {"message": "Streaming is not supported"},
            (WHOLE, TOOLS),
            [(PARTS, TOOLS), (WHOLE, TOOLS)],
        ),
    ],
    ids=["tools with a 404", "tools with a 400", "parts with a 400", "parts, 404"],
)
def test_a_server_that_cannot_take_tools_or_parts_still_answers_a_watched_call(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: int,
    error: dict[str, Any],
    answers: tuple[bool, bool],
    calls: list[tuple[bool, bool]],
) -> None:
    with _server(status, error, answers=answers) as (url, seen):
        result = _watched(monkeypatch, url, tmp_path)

    assert result.success, result.error_message
    assert result.content == "It adds."
    assert seen == calls


def _watched(monkeypatch: pytest.MonkeyPatch, url: str, root: Path | None) -> Any:
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _url: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _url: None)
    watching = answer_parts.listener.set(lambda _so_far: None)
    try:
        return effect.HandlerLlmDelegationCall()(
            ModelLlmDelegationCallRequest(
                request_id="r",
                correlation_id="c",
                causation_id="c",
                model_id="first",
                endpoint_ref=url,
                prompt="p",
                prompt_hash="h",
                timeout_seconds=10.0,
                file_tools_root=None if root is None else str(root),
            )
        )
    finally:
        answer_parts.listener.reset(watching)
