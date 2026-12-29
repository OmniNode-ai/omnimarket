# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC49: a call that still delivers tokens is cut by silence, not by a total.

The settings store's code budget record names ``stream_idle_bound_s``. With it, the
inference effect reads the answer in parts: a call that keeps sending tokens runs on,
a call that stops is cut after the idle bound, and a server that sends nothing in
parts is held to the limit that follows from the output limit and is named.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import uuid4

import httpx
import pytest
import yaml
from omnibase_core.models.delegation.wire import (
    ModelDelegationRequest,
    ModelInferenceIntent,
)

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.routing.measured_correct_ceiling import (
    CODE_BUDGET_OVERLAY_ID,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as effect,
)

pytestmark = pytest.mark.unit

_MODEL = "test-model"


class _Store:
    """A settings store that holds one record of the code budget overlay, or none."""

    def __init__(self, document: dict[str, Any] | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == CODE_BUDGET_OVERLAY_ID
        return None if self._document is None else {"document": self._document}


def _declare_store(
    monkeypatch: pytest.MonkeyPatch, document: dict[str, Any] | None
) -> None:
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_args, **_kwargs: _Store(document),
    )


def _store_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    idle_s: float | None,
    class_budget_s: float = 30.0,
) -> None:
    document: dict[str, Any] = {
        "class_budgets_s": {"code_generation": class_budget_s},
        "sizing_margin": 1.5,
        "round_up_to_s": 60,
        "min_completed_samples": 3,
        "ceiling_s": class_budget_s,
        "input_ceilings": {"local-coder": {"code_generation": 65536}},
    }
    if idle_s is not None:
        document["stream_idle_bound_s"] = idle_s
    path = tmp_path / CODE_BUDGET_OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    _declare_store(monkeypatch, document)


def _event(delta: dict[str, str], finish: str | None = None) -> bytes:
    part = {
        "id": "chatcmpl-parts",
        "model": _MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(part)}\n\n".encode()


@contextmanager
def _server(
    *,
    tokens: int = 0,
    interval_s: float = 0.3,
    then: str = "finish",
    hold_s: float = 6.0,
    refuse_parts: int | None = None,
    status: int = 200,
    whole: bool = False,
    tool_refusals: int = 0,
    tool_refusal_after_s: float = 0.0,
    asked: list[dict[str, Any]] | None = None,
) -> Iterator[str]:
    """``then`` after the tokens: finish, keepalive (comments), empty (parts with no token) or silent."""
    stop = Event()
    refused: list[None] = []
    body = json.dumps(
        {
            "id": "chatcmpl-whole",
            "choices": [{"message": {"content": "whole answer"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        }
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self) -> None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _whole(self, code: int, content: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _say(self, content: bytes) -> None:
            self.wfile.write(content)
            self.wfile.flush()

        def do_POST(self) -> None:
            payload = json.loads(
                self.rfile.read(int(self.headers["Content-Length"])).decode()
            )
            if asked is not None:
                asked.append(payload)
            if len(refused) < tool_refusals:
                refused.append(None)
                stop.wait(tool_refusal_after_s)
                self._whole(
                    500, b"output does not match the expected peg-native format"
                )
                return
            if status != 200:
                self._whole(status, b'{"error": {"message": "slow down"}}')
                return
            if payload.get("stream") and refuse_parts is not None:
                self._whole(refuse_parts, b'{"error": {"message": "no stream"}}')
                return
            if not payload.get("stream") or whole:
                self._whole(200, body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for number in range(tokens):
                    if stop.wait(interval_s):
                        return
                    self._say(_event({"content": f"w{number} "}))
                if then == "finish":
                    self._say(_event({}, "stop") + b"data: [DONE]\n\n")
                    return
                ends_at = time.monotonic() + hold_s
                while time.monotonic() < ends_at:
                    if then == "keepalive":
                        self._say(b": still here\n\n")
                    elif then == "empty":
                        self._say(_event({"content": ""}))
                    if stop.wait(0.1):
                        return
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        thread.join()


def _call(base_url: str, *, timeout_s: float = 20.0) -> tuple[Any, float]:
    intent = ModelInferenceIntent(
        base_url=base_url,
        model=_MODEL,
        system_prompt="system",
        prompt="Write a test.",
        max_tokens=512,
        timeout_seconds=timeout_s,
        correlation_id=uuid4(),
    )
    started = time.monotonic()
    result = effect.HandlerInferenceIntent().handle(intent)
    return result, time.monotonic() - started


def test_no_idle_bound_is_read_unless_the_record_names_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=None)
    assert effect.HandlerInferenceIntent()._stream_idle_bound_s() is None

    _store_record(tmp_path, monkeypatch, idle_s=45)
    assert effect.HandlerInferenceIntent()._stream_idle_bound_s() == 45.0


def test_a_store_with_no_record_gives_no_idle_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare_store(monkeypatch, None)

    assert effect.HandlerInferenceIntent()._stream_idle_bound_s() is None


def test_an_idle_bound_of_nothing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=0)

    with pytest.raises(NodeOverlayError):
        effect.HandlerInferenceIntent()._stream_idle_bound_s()


def test_without_a_stored_idle_bound_the_class_budget_still_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=None, class_budget_s=1.0)

    # An intent that names no task class is held to the record's ceiling.
    with _server(tool_refusals=1, tool_refusal_after_s=3.0) as url:
        result, elapsed = _call(url)

    assert "resolved timeout of 1.000s" in result.error_message
    assert elapsed < 2.5


def test_without_a_stored_idle_bound_the_answer_is_asked_for_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=None)
    asked: list[dict[str, Any]] = []

    with _server(asked=asked) as url:
        result, _ = _call(url)

    assert result.content == "whole answer"
    assert "stream" not in asked[0]


def test_without_a_stored_idle_bound_a_timeout_keeps_the_transports_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=None)

    def _time_out(*_args: object, **_kwargs: object) -> None:
        raise httpx.ReadTimeout("the upstream's own words")

    monkeypatch.setattr(httpx.Client, "post", _time_out)

    with _server() as url:
        result, _ = _call(url)

    assert result.error_message.startswith("the upstream's own words")


def test_a_call_that_still_delivers_tokens_outlives_the_class_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.5, class_budget_s=1.0)

    with _server(tokens=8, interval_s=0.3) as url:
        result, elapsed = _call(url)

    assert result.error_message == ""
    assert result.content.startswith("w0 w1 ")
    assert result.content.strip().endswith("w7")
    assert elapsed > 2.0


@pytest.mark.parametrize("then", ["keepalive", "silent", "empty"])
def test_a_call_that_stops_delivering_is_cut_at_the_idle_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)

    with _server(tokens=2, interval_s=0.1, then=then) as url:
        result, elapsed = _call(url)

    assert result.content == ""
    assert "no token arrived for 1s" in result.error_message
    assert "provider call timed out" in result.error_message
    assert "resolved timeout of 1.000s" in result.error_message
    assert elapsed < 4.0


@pytest.mark.parametrize("then", ["keepalive", "silent"])
def test_a_model_that_streams_nothing_is_held_to_the_derived_limit_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=0.2, class_budget_s=0.5)
    derived: list[int] = []

    def _derived_ms(max_tokens: int) -> int:
        derived.append(max_tokens)
        return 1500

    monkeypatch.setattr(effect, "output_timeout_ms", _derived_ms)

    with _server(tokens=0, then=then) as url:
        result, elapsed = _call(url)

    assert derived == [512]
    assert f"{_MODEL} streamed nothing" in result.error_message
    assert "resolved timeout of 1.500s" in result.error_message
    # Neither the idle bound nor the class budget cuts before the first token.
    assert 1.3 < elapsed < 4.0


def test_the_derived_limit_never_passes_the_limit_the_call_came_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=0.2)

    with _server(tokens=0, then="silent") as url:
        result, elapsed = _call(url, timeout_s=1.5)

    assert "streamed nothing" in result.error_message
    assert "resolved timeout of 1.500s" in result.error_message
    assert elapsed < 4.0


def test_the_clock_of_a_call_ends_on_silence_or_on_the_limit_it_came_with() -> None:
    clock = effect.CallClock(
        started=100.0, total_seconds=50.0, silent_seconds=80.0, idle_seconds=10.0
    )
    assert clock.streamed_nothing
    assert (clock.ends_at(), clock.limit_seconds()) == (150.0, 50.0)

    clock.token_arrived(120.0)
    assert not clock.streamed_nothing
    assert (clock.ends_at(), clock.limit_seconds()) == (130.0, 10.0)
    assert clock.cut_reason("m") == "no token arrived for 10s from m"

    clock.token_arrived(145.0)
    assert (clock.ends_at(), clock.limit_seconds()) == (150.0, 50.0)
    assert clock.cut_reason("m").startswith("the time limit passed")


@pytest.mark.parametrize("then", ["keepalive", "empty"])
def test_the_thread_that_reads_ends_with_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """Not only the one that waits for it: the connection is let go."""
    _store_record(tmp_path, monkeypatch, idle_s=0.5)
    before = set(threading.enumerate())

    with _server(tokens=1, interval_s=0.05, then=then) as url:
        _call(url)
        time.sleep(1.0)
        readers = [
            thread
            for thread in set(threading.enumerate()) - before
            if thread.name.startswith("inference-call")
        ]

        assert not [thread for thread in readers if thread.is_alive()]


def test_the_callers_limit_still_cuts_a_call_that_delivers_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)

    with _server(tokens=40, interval_s=0.2) as url:
        result, elapsed = _call(url, timeout_s=1.5)

    assert result.content == ""
    assert "time limit passed while tokens still arrived" in result.error_message
    assert elapsed < 3.5


@pytest.mark.parametrize("refusal", [400, 500])
def test_a_server_that_refuses_parts_is_asked_again_for_the_whole_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: int
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)
    asked: list[dict[str, Any]] = []

    with _server(refuse_parts=refusal, asked=asked) as url:
        result, _ = _call(url)

    assert result.content == "whole answer"
    assert [bool(payload.get("stream")) for payload in asked] == [True, False]


def test_a_server_that_answers_whole_is_read_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)

    with _server(whole=True) as url:
        result, _ = _call(url)

    assert result.content == "whole answer"
    assert f"{_MODEL} streamed nothing" in caplog.text


def test_a_server_that_streams_is_not_named_as_streaming_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)

    with _server(tokens=2, interval_s=0.05) as url:
        result, _ = _call(url)

    assert result.content.strip() == "w0 w1"
    assert "streamed nothing" not in caplog.text


def test_a_refused_call_keeps_the_providers_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=1.0)
    asked: list[dict[str, Any]] = []

    with _server(status=429, asked=asked) as url:
        result, _ = _call(url)

    assert result.content == ""
    assert "429" in result.error_message
    assert "slow down" in result.error_message
    assert len(asked) == 1


def test_the_second_ask_after_a_tool_call_is_not_held_to_the_class_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=2.0, class_budget_s=0.5)
    asked: list[dict[str, Any]] = []

    # Parts are refused, then the whole answer is, both as a tool call.
    with _server(
        tokens=2,
        interval_s=0.05,
        tool_refusals=2,
        tool_refusal_after_s=0.4,
        asked=asked,
    ) as url:
        result, _ = _call(url)

    assert result.content.strip() == "w0 w1"
    assert len(asked) == 3


def test_no_second_ask_when_the_time_limit_has_no_room_for_a_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=2.0)
    asked: list[dict[str, Any]] = []

    with _server(tool_refusals=2, tool_refusal_after_s=0.7, asked=asked) as url:
        result, _ = _call(url, timeout_s=2.0)

    assert "expected peg-native format" in result.error_message
    assert len(asked) == 2


def _routed_timeout(*, limit_s: int | None) -> float:
    request = ModelDelegationRequest(
        prompt="Say hello.",
        task_type="document",
        correlation_id=uuid4(),
        emitted_at=datetime.now(UTC) - timedelta(seconds=60),
        requested_timeout_seconds=limit_s,
    )
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(request)
    events = handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=request.correlation_id,
            task_type=request.task_type,
            selected_model="model-a",
            selected_backend_id=uuid4(),
            endpoint_url="http://model.invalid/v1/chat/completions",
            cost_tier="low",
            max_context_tokens=32768,
            max_tokens=2048,
            system_prompt="system",
            rationale="test",
            tier_name="local",
            timeout_ms=300_000,
        )
    )
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    return float(intent.timeout_seconds)


@pytest.mark.usefixtures("stub_provider_quota_reader")
def test_with_an_idle_bound_the_routed_total_no_longer_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=30)

    assert _routed_timeout(limit_s=None) == 600.0
    assert 100 < _routed_timeout(limit_s=180) <= 120


@pytest.mark.usefixtures("stub_provider_quota_reader")
def test_without_an_idle_bound_the_routed_total_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_record(tmp_path, monkeypatch, idle_s=None)

    assert _routed_timeout(limit_s=None) == 300.0


@pytest.mark.usefixtures("stub_provider_quota_reader")
def test_a_store_with_no_record_keeps_the_routed_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare_store(monkeypatch, None)

    assert _routed_timeout(limit_s=None) == 300.0
