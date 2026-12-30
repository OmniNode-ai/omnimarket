# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One C16 submission: a 503 the gateway could not authenticate is sent once more (OMN-18925)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnimarket.inference.secret_store_resolver import SecretResolutionError
from omnimarket.nodes.node_c16_gateway_submit_effect.handlers.handler_c16_gateway_submit import (
    HandlerC16GatewaySubmit,
)
from omnimarket.nodes.node_c16_gateway_submit_effect.models.model_c16_gateway_submit import (
    ModelC16GatewaySubmitRequest,
)

pytestmark = pytest.mark.unit

KEY_ENV = "C16_TEST_KEY"
KEY = "k-not-a-real-key"
UNAVAILABLE = {"detail": "authentication is temporarily unavailable"}
ADMITTED = {"workflow_id": "wf-1"}
NODE = "node_c16_gateway_submit_effect"
MODULE = f"omnimarket.nodes.{NODE}"


class _Http:
    """Answers each send with the next scripted answer and keeps what was sent."""

    def __init__(self, *answers: tuple[int | None, object, str | None]) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        *,
        api_key: str,
        timeout: float,
        body: Mapping[str, object] | None = None,
    ) -> tuple[int | None, object, str | None]:
        assert body is not None
        self.sent.append(
            {
                "method": method,
                "url": url,
                "api_key": api_key,
                "timeout": timeout,
                "body": dict(body),
            }
        )
        return self.answers.pop(0)


@pytest.fixture(autouse=True)
def _key_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default secret store reads the reference from the environment."""
    monkeypatch.setenv(KEY_ENV, KEY)


def _request(**over: Any) -> ModelC16GatewaySubmitRequest:
    fields: dict[str, Any] = {
        "url": "http://gateway.invalid/v1/workflows",
        "workflow_type": "delegate-skill",
        "payload": {"task_type": "test"},
        "api_key_ref": KEY_ENV,
        "timeout_s": 7.0,
        "refusal_pause_s": 3.0,
    }
    return ModelC16GatewaySubmitRequest(**(fields | over))


def _run(http: _Http, **over: Any) -> tuple[Any, list[float]]:
    pauses: list[float] = []
    handler = HandlerC16GatewaySubmit(http=http, sleep=pauses.append)
    return handler.handle(_request(**over)), pauses


def test_refused_then_admitted_is_graded_on_the_second_send() -> None:
    http = _Http((503, UNAVAILABLE, None), (202, ADMITTED, None))
    result, pauses = _run(http)

    assert (result.submit_status, result.workflow_id, result.error) == (
        202,
        "wf-1",
        None,
    )
    assert pauses == [3.0]
    (first,) = result.refused
    assert first.submit_status == 503
    assert first.error is not None
    assert first.error.startswith("submit answered 503")
    ids = [sent["body"]["correlation_id"] for sent in http.sent]
    assert ids == [first.correlation_id, result.correlation_id]
    assert ids[0] != ids[1]


def test_the_send_carries_the_request_and_the_key_of_the_named_variable() -> None:
    http = _Http((202, ADMITTED, None))
    result, pauses = _run(http)

    (sent,) = http.sent
    assert (sent["method"], sent["url"], sent["api_key"], sent["timeout"]) == (
        "POST",
        "http://gateway.invalid/v1/workflows",
        KEY,
        7.0,
    )
    assert sent["body"] == {
        "workflow_type": "delegate-skill",
        "payload": {"task_type": "test"},
        "correlation_id": result.correlation_id,
    }
    assert pauses == []
    assert result.refused == ()
    assert KEY not in result.model_dump_json()


def test_refused_on_both_sends_stays_refused_after_two_sends() -> None:
    http = _Http((503, UNAVAILABLE, None), (503, UNAVAILABLE, None))
    result, _ = _run(http)

    assert result.submit_status == 503
    assert result.workflow_id is None
    assert result.error is not None
    assert "503" in result.error
    assert len(result.refused) == 1
    assert len(http.sent) == 2


@pytest.mark.parametrize(
    "answer",
    [
        (503, {"detail": "the runtime is draining"}, None),
        (401, UNAVAILABLE, None),
        (503, "authentication is temporarily unavailable", None),
    ],
    ids=["other-503", "other-status", "body-not-an-object"],
)
def test_any_other_refusal_is_sent_once(
    answer: tuple[int | None, object, str | None],
) -> None:
    http = _Http(answer)
    result, pauses = _run(http)

    assert len(http.sent) == 1
    assert pauses == []
    assert result.refused == ()
    assert result.submit_status == answer[0]
    assert result.error is not None


def test_no_pause_given_never_sends_again() -> None:
    http = _Http((503, UNAVAILABLE, None))
    result, pauses = _run(http, refusal_pause_s=None)

    assert len(http.sent) == 1
    assert pauses == []
    assert result.refused == ()


def test_a_submit_with_no_answer_keeps_its_resend_under_the_same_id() -> None:
    http = _Http((None, None, "TimeoutError"), (202, ADMITTED, None))
    result, pauses = _run(http)

    ids = {sent["body"]["correlation_id"] for sent in http.sent}
    assert ids == {result.correlation_id}
    assert len(http.sent) == 2
    assert result.resent is True
    assert result.refused == ()
    assert pauses == []


def test_no_answer_twice_keeps_the_transport_error_type() -> None:
    http = _Http((None, None, "TimeoutError"), (None, None, "TimeoutError"))
    result, _ = _run(http)

    assert result.submit_status is None
    assert result.error == "TimeoutError"


def test_a_blank_workflow_id_is_not_an_id() -> None:
    result, _ = _run(_Http((202, {"workflow_id": "  "}, None)))

    assert result.workflow_id is None


@pytest.mark.parametrize("stored", [None, "  "], ids=["unset", "blank"])
def test_without_a_key_nothing_is_sent(
    stored: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if stored is None:
        monkeypatch.delenv(KEY_ENV)
    else:
        monkeypatch.setenv(KEY_ENV, stored)
    http = _Http((202, ADMITTED, None))
    handler = HandlerC16GatewaySubmit(http=http, sleep=lambda _: None)

    with pytest.raises((ValueError, SecretResolutionError), match=KEY_ENV):
        handler.handle(_request())
    assert http.sent == []


@contextmanager
def _gateway(
    *answers: tuple[int, dict[str, str]],
) -> Iterator[tuple[str, list[tuple[str, str | None]]]]:
    """A loopback gateway; yields its workflows URL and the (path, key) of each send."""
    scripted = list(answers)
    seen: list[tuple[str, str | None]] = []

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            seen.append((self.path, self.headers.get("x-api-key")))
            status, body = scripted.pop(0)
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1/workflows", seen
    finally:
        server.shutdown()
        server.server_close()


def _command(
    request: str, env: dict[str, str], tmp_path: Path
) -> tuple[subprocess.CompletedProcess[str], str]:
    """``onex node`` by contract, as the probe runs it; also the state file's text."""
    given = tmp_path / "request.json"
    given.write_text(request, encoding="utf-8")
    state = tmp_path / "state"
    child = {k: v for k, v in os.environ.items() if k != KEY_ENV} | env
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnibase_core.cli.cli_commands",
            "node",
            NODE,
            "--input",
            str(given),
            "--backend",
            "event_bus=inmemory",
            "--state-root",
            str(state),
        ],
        env=child,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    recorded = state / "workflow_result.json"
    return done, recorded.read_text(encoding="utf-8") if recorded.exists() else ""


def test_the_command_resubmits_over_http_and_records_no_key(tmp_path: Path) -> None:
    with _gateway((503, UNAVAILABLE), (202, ADMITTED)) as (url, seen):
        done, recorded = _command(
            _request(url=url, refusal_pause_s=0).model_dump_json(),
            {KEY_ENV: KEY},
            tmp_path,
        )

    assert done.returncode == 0, done.stderr
    assert "wf-1" in recorded
    assert seen == [("/v1/workflows", KEY)] * 2
    assert KEY not in done.stdout + done.stderr + recorded


def test_the_command_fails_when_it_cannot_send(tmp_path: Path) -> None:
    with _gateway((202, ADMITTED)) as (url, seen):
        done, _ = _command(_request(url=url).model_dump_json(), {}, tmp_path)

    assert done.returncode != 0
    assert seen == []


def test_the_contract_names_the_handler_and_the_entry_point_is_registered() -> None:
    from importlib.metadata import entry_points
    from importlib.resources import files

    import yaml

    contract = yaml.safe_load(files(MODULE).joinpath("contract.yaml").read_text())
    assert contract["handler"]["class"] == HandlerC16GatewaySubmit.__name__
    assert contract["handler"]["module"] == HandlerC16GatewaySubmit.__module__
    names = {p.name: p.value for p in entry_points(group="onex.nodes")}
    assert names[NODE] == MODULE
