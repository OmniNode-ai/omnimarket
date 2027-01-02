# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed local model is re-checked by itself (OMN-26620 AC97 point 7).

The operator 2026-12-04: "but it maybe fixed and online then?" and "fix it".

Failure modes:
  C1  a server that came back is not used until someone tests it by hand.
  C2  a request goes to a server within 5 minutes of the model's failure.
  C3  a model still not answering is used, or its new failure time is not kept.
  C4  a dead or slow server costs more than the 3 second limit.
  C5  a pin, or a model that never failed, is asked about.
  C6  opening the Models page does not re-check.
  C7  the result does not name what happened.
"""

from __future__ import annotations

import json
import socket
import struct
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers.routing import local_byok_route
from omnimarket.handlers.routing.local_byok_route import (
    recheck_failed_local_models,
    registered_local_model_routes,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    _LOCAL_URL_DEFAULTS,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.cli.test_local_failed_skip_omn26620 import _dispatch, _Effect
from tests.unit.nodes.node_onex_setup_effect import tui_parts
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
)

#: A name replaced in cli_tui is replaced in every file of the onex TUI (OMN-26620 AC203).
monkeypatch = tui_parts.monkeypatch

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

__all__ = ["offline"]

_A = "qwen3-coder-30b"
_B = "llama-3.3-8b"
_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


class _Server:
    """A local model server: its listed models, how slow, and what was asked."""

    def __init__(self) -> None:
        self.models: list[str] = [_A, _B]
        self.asked: list[str] = []
        self.delay = 0.0
        self.release = (
            threading.Event()
        )  # set at teardown: no handler outlives its test
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                server.asked.append(self.path)
                server.release.wait(server.delay)
                body = json.dumps(
                    {"object": "list", "data": [{"id": m} for m in server.models]}
                ).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    return  # the client timed out and left: that is the case under test

            def log_message(self, *_args: object) -> None:
                return

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request: Any, client_address: Any) -> None:
                """A client that timed out and left is the point of a slow server."""
                if not isinstance(sys.exc_info()[1], ConnectionError):
                    super().handle_error(request, client_address)

        self.http = Quiet(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.http.server_address[1]}"


@pytest.fixture(autouse=True)
def _a_person_is_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Models page is behind the sign-in screen for an install that asks for one
    (the omninode-onex launcher is installed in CI, OMN-19998), and this machine's own
    sign-in is never read: the page opens for a signed-in person, as in
    tests/unit/nodes/node_onex_setup_effect/conftest.py."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: "person@example.test")
    monkeypatch.setattr(
        cli_tui, "who_and_how", lambda _node: ("person@example.test", "")
    )
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: True, raising=False)


@pytest.fixture
def fake() -> Iterator[_Server]:
    server = _Server()
    thread = threading.Thread(target=server.http.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.http.shutdown()
        server.http.server_close()


@pytest.fixture(autouse=True)
def _a_person_is_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app asks the stored sign-in before its first status read, and a missing
    package version now asks for one (OMN-25070 amendment 8): this machine's own is
    never read, so the page under test opens."""
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: "person@example.test")
    monkeypatch.setattr(
        cli_tui, "who_and_how", lambda _node: ("person@example.test", "")
    )


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: state_dir / "delegation.sqlite",
    )
    monkeypatch.setenv(
        "BIFROST_OVERLAY_PATH", str(state_dir / "bifrost_overrides.yaml")
    )
    return state_dir


def _declare(state: Path, base: str, *, failed_at: datetime) -> None:
    """Models A (failed at ``failed_at``) and B (passed) on ``base``."""
    endpoint = f"{base}/v1/chat/completions"
    ids = {"local-url": _A, "local-url-2": _B}
    (state / "bifrost_overrides.yaml").write_text(
        yaml.safe_dump(
            {
                "backends": [
                    {
                        "backend_id": backend,
                        "endpoint_url": endpoint,
                        "model_name": model,
                        **_LOCAL_URL_DEFAULTS,
                    }
                    for backend, model in ids.items()
                ]
            }
        ),
        encoding="utf-8",
    )
    (state / "model_tests.json").write_text(
        json.dumps(
            {
                f"local:{backend}": {
                    "provider": "local",
                    "status": "failed" if model == _A else "passed",
                    "tested_at": failed_at.isoformat(),
                    "backend_id": backend,
                    "model": model,
                    "endpoint": endpoint,
                    "reason": "connection refused" if model == _A else None,
                }
                for backend, model in ids.items()
            }
        ),
        encoding="utf-8",
    )


def _record(state: Path, backend: str = "local-url") -> dict[str, Any]:
    data = json.loads((state / "model_tests.json").read_text("utf-8"))
    return cast("dict[str, Any]", data[f"local:{backend}"])


def _routed() -> list[str]:
    return [r.model_id for r in registered_local_model_routes("research")]


def _check(at: datetime) -> list[tuple[str, bool]]:
    return [(c.model_id, c.back) for c in recheck_failed_local_models(now=lambda: at)]


def test_a_server_that_came_back_is_recorded_passed(state: Path, fake: _Server) -> None:
    """C1, C5: only the failed model is asked about."""
    _declare(state, fake.base, failed_at=_NOW - timedelta(minutes=6))
    assert _routed() == [_B]
    assert _check(_NOW) == [(_A, True)]
    assert fake.asked == ["/v1/models"]
    assert _record(state)["status"] == "passed"
    assert _record(state)["tested_at"] == _NOW.isoformat(timespec="seconds")
    assert _routed() == [_A, _B]


@pytest.mark.parametrize("age", [timedelta(seconds=10), timedelta(minutes=5)])
def test_nothing_is_asked_within_five_minutes(
    state: Path, fake: _Server, age: timedelta
) -> None:
    """C2."""
    _declare(state, fake.base, failed_at=_NOW - age)
    assert _check(_NOW) == []
    assert fake.asked == []
    assert _routed() == [_B]


def test_still_not_listed_keeps_the_new_time(state: Path, fake: _Server) -> None:
    """C3: and then one request per 5 minutes."""
    fake.models = [_B]
    _declare(state, fake.base, failed_at=_NOW - timedelta(minutes=6))
    assert _check(_NOW) == [(_A, False)]
    assert _record(state)["status"] == "failed"
    assert _record(state)["tested_at"] == _NOW.isoformat(timespec="seconds")
    assert _check(_NOW + timedelta(minutes=4)) == []
    assert len(fake.asked) == 1
    assert _check(_NOW + timedelta(minutes=6)) == [(_A, False)]
    assert len(fake.asked) == 2
    assert _routed() == [_B]


def test_a_slow_server_costs_no_more_than_the_limit(state: Path, fake: _Server) -> None:
    """C4."""
    fake.delay = 12.0
    _declare(state, fake.base, failed_at=_NOW - timedelta(minutes=6))
    started = time.monotonic()
    assert _check(_NOW) == [(_A, False)]
    assert time.monotonic() - started < 8.0
    assert _record(state)["status"] == "failed"


def _notes(result: dict[str, Any]) -> str:
    return " | ".join(result.get("local_model_notes") or [])


def test_a_run_uses_a_model_that_came_back(
    state: Path,
    fake: _Server,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Falsifier 3."""
    _declare(state, fake.base, failed_at=datetime.now(UTC) - timedelta(minutes=6))
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [_A], result
    assert _record(state)["status"] == "passed"
    assert f"{_A} is back online" in _notes(result), result


def test_a_run_soon_after_the_failure_asks_nothing(
    state: Path,
    fake: _Server,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Falsifier 4."""
    _declare(state, fake.base, failed_at=datetime.now(UTC) - timedelta(minutes=1))
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert fake.asked == []
    assert effect.calls == [_B], result
    assert "failed its last test" in _notes(result), result


def test_a_run_says_a_model_is_still_not_answering(
    state: Path,
    fake: _Server,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """C3, C7."""
    fake.models = [_B]
    _declare(state, fake.base, failed_at=datetime.now(UTC) - timedelta(minutes=6))
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [_B], result
    assert f"{_A} skipped: still not answering" in _notes(result), result


def test_a_pinned_run_asks_nothing(
    state: Path,
    fake: _Server,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """C5."""
    _declare(state, fake.base, failed_at=datetime.now(UTC) - timedelta(minutes=6))
    effect = _Effect()
    _dispatch(monkeypatch, tmp_path, effect, backend_id="local-url")
    assert fake.asked == []
    assert effect.calls == [_A]


async def test_the_callers_result_carries_no_notes_key_in_0_0_3() -> None:
    # Amended 2026-12-07 (OMN-26620, operator ruling "Notes out of 0.0.3"): the
    # notes stay in the local run's own result, never on the wire, because the
    # omniclaude-pinned consumer refuses the key (Wire Compatibility Gate,
    # OMN-18868). Re-adding the field to the wire models fails here.
    """C7: the typed response ``onex delegate`` prints, not only the port's dict."""
    said = f"{_A} is back online"

    class _Port:
        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            return {
                "status": "completed",
                "content": "done",
                "model_name": _A,
                "quality_gate_passed": True,
                "quality_score": 1.0,
                "local_model_notes": [said],
            }

    handler = HandlerDelegateSkill(
        object(), dispatch_port=cast(ProtocolDelegationDispatchPort, _Port())
    )
    from omnimarket.models.delegation.wire.model_delegate_skill_request import (
        ModelDelegateSkillRequest,
    )

    terminal = await handler.handle(
        ModelDelegateSkillRequest(
            prompt="summarize",
            task_type="document",
            source="claude-code",
            correlation_id=uuid4(),
        )
    )
    assert "local_model_notes" not in type(terminal).model_fields
    assert said not in terminal.model_dump_json()
    # Positive control: the run itself still answered.
    assert terminal.status == "completed", terminal


@pytest.mark.parametrize("listed", [True, False])
async def test_opening_models_rechecks(
    state: Path, fake: _Server, listed: bool
) -> None:
    """C6: the same check, with a fake clock, from opening the page."""
    fake.models = [_A, _B] if listed else [_B]
    _declare(state, fake.base, failed_at=_NOW - timedelta(minutes=6))

    def chosen() -> ModelTuiSelection:
        status = "ready" if _record(state)["status"] == "passed" else "failed"
        return ModelTuiSelection(
            entries=(model_entry(_A, provider="local", url=fake.base, status=status),)
        )

    the_app = app(chosen=chosen)
    the_app.recheck_local = partial(recheck_failed_local_models, now=lambda: _NOW)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        for _ in range(100):
            await settle(pilot, 2)
            if _record(state)["tested_at"].startswith("2026-12-04T12:00"):
                break
        await settle(pilot, 20)
        assert fake.asked == ["/v1/models"]
        screen = screen_text(the_app)
        assert (f"{_A} is back online." in screen) == listed, screen
        assert ("SKIPPED" in screen) != listed, screen


def test_the_app_rechecks_with_the_routers_own_check(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C6: one check, shared; reached only when a local test has failed."""
    asked: list[bool] = []

    def check() -> tuple[()]:
        asked.append(True)
        return ()

    monkeypatch.setattr(local_byok_route, "recheck_failed_local_models", check)
    assert app().recheck_local() == ()
    assert asked == []
    _declare(state, "http://127.0.0.1:9", failed_at=_NOW)
    assert app().recheck_local() == ()
    assert asked == [True]


def test_a_client_that_hung_up_leaves_nothing_on_stderr(
    fake: _Server, capfd: pytest.CaptureFixture[str]
) -> None:
    """A slow reply to a client that left must not print into a later test.

    The handler thread outlives the test that started it; its traceback went to
    whatever stderr the next test held, and a CLI test read it as output.
    """
    fake.delay = 0.3
    host, port = fake.http.server_address[:2]
    with socket.create_connection((str(host), port)) as client:
        client.sendall(b"GET /v1/models HTTP/1.1\r\nHost: x\r\n\r\n")
        client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    time.sleep(0.8)
    assert capfd.readouterr().err == ""


def test_a_client_that_left_leaves_nothing_on_stderr(
    fake: _Server, capsys: pytest.CaptureFixture[str]
) -> None:
    """A client that timed out and closed before the slow answer must not make
    the handler thread print a BrokenPipeError traceback later, into whichever
    test's captured stderr is open then (Tests (Split 1/20), 2026-12-09: it
    landed in a CliRunner output)."""
    fake.delay = 0.5
    with socket.create_connection(("127.0.0.1", fake.http.server_address[1])) as sock:
        sock.sendall(b"GET /v1/models HTTP/1.1\r\nHost: x\r\n\r\n")
    time.sleep(1.5)
    assert capsys.readouterr().err == ""
