# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five findings of the independent review of point 7, replayed (OMN-26620 AC97).

R1  a server that trickles its list passes after the 3 second limit.
R2  two failed models on one silent server cost two timeouts.
R3  two callers at once both ask about the same model.
R4  the Models page's details read contacts a failed server.
R5  a failure time rounded down allows a retry before five minutes.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.handlers.routing import local_byok_route
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from tests.unit.cli.test_local_recheck_omn26620 import (
    _A,
    _B,
    _NOW,
    _check,
    _declare,
    _record,
    _routed,
    _Server,
    fake,
    state,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import app

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

__all__ = ["fake", "state"]

_STALE = _NOW - timedelta(minutes=6)


def _fail(state: Path, backend: str, at: datetime) -> None:
    path = state / "model_tests.json"
    data = json.loads(path.read_text("utf-8"))
    data[f"local:{backend}"].update(status="failed", tested_at=at.isoformat())
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def trickle() -> Iterator[SimpleNamespace]:
    """A valid list naming A, sent a byte a second for five seconds.

    ``finished`` holds an item once the whole list has been sent.
    """
    finished: list[bool] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"data": [{"id": _A}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body) + 5))
            self.end_headers()
            try:
                for _ in range(5):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(1)
                self.wfile.write(body)
                finished.append(True)
            except OSError:
                return

        def log_message(self, *_args: object) -> None:
            return

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = True
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield SimpleNamespace(
            url=f"http://127.0.0.1:{http.server_address[1]}", finished=finished
        )
    finally:
        http.shutdown()
        http.server_close()


def test_the_limit_is_for_the_whole_answer(
    state: Path, trickle: SimpleNamespace
) -> None:
    """R1. The answer is given while the server is still trickling its list.

    The server's own progress is the clock, so a stalled runner moves both: a
    fixed second count failed here at 4.3 seconds under load with the limit kept.
    """
    _declare(state, trickle.url, failed_at=_STALE)
    assert _check(_NOW) == [(_A, False)]
    assert trickle.finished == []
    assert _record(state)["status"] == "failed"


def test_one_silent_server_costs_one_timeout(state: Path, fake: _Server) -> None:
    """R2."""
    fake.delay = 8.0
    _declare(state, fake.base, failed_at=_STALE)
    _fail(state, "local-url-2", _STALE)
    started = time.monotonic()
    assert _check(_NOW) == [(_A, False), (_B, False)]
    assert time.monotonic() - started < 4.5
    assert fake.asked == ["/v1/models"]


@pytest.mark.parametrize("listed", [[_A, _B], [_B]])
def test_a_sibling_in_its_cooldown_is_left_alone(
    state: Path, fake: _Server, listed: list[str]
) -> None:
    """R2, as re-checked: the 5 minutes are each model's own. One answer for the
    due model does not settle one that failed 65 seconds ago on that server."""
    fake.models = listed
    _declare(state, fake.base, failed_at=_STALE)
    _fail(state, "local-url-2", _NOW - timedelta(seconds=65))
    sibling = _record(state, "local-url-2")
    assert _check(_NOW) == [(_A, _A in listed)]
    assert fake.asked == ["/v1/models"]
    assert _record(state, "local-url-2") == sibling
    assert _routed() == ([_A] if _A in listed else [])


def test_two_callers_at_once_ask_once(
    state: Path, fake: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3: a slow write widens the gap between reading and claiming."""
    fake.models = [_B]
    _declare(state, fake.base, failed_at=_STALE)
    write = local_byok_route._write_record

    def slow(*args: Any) -> None:
        time.sleep(0.2)
        write(*args)

    monkeypatch.setattr(local_byok_route, "_write_record", slow)
    callers = [threading.Thread(target=_check, args=(_NOW,)) for _ in range(4)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(30)
    assert fake.asked == ["/v1/models"]


async def test_the_details_read_leaves_a_failed_server_alone() -> None:
    """R4."""
    base = "http://192.0.2.10:8000"

    def item(model: str, status: str) -> dict[str, object]:
        return {
            "model": model,
            "base_url": base,
            "last_test": {
                "provider": "local",
                "status": status,
                "tested_at": datetime.now(UTC).isoformat(),
                "model": model,
                "endpoint": f"{base}/v1/chat/completions",
            },
        }

    def listing(*items: dict[str, object]) -> str:
        return json.dumps(
            {"provider": "local", "set_up": True, "local_models": list(items)}
        )

    asked: list[tuple[str, tuple[str, ...]]] = []

    def read(url: str, models: tuple[str, ...]) -> dict[str, Any]:
        asked.append((url, models))
        return {}

    rows = [listing(item(_A, "failed"))]

    class Runner(HandlerOnexCommand):
        async def capture(
            self, args: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if args[:2] == ("models", "list"):
                return 0, rows[0], ""
            return 0, json.dumps({"connections": [], "tests": []}), ""

    the_app = app()
    the_app._runner = Runner()
    the_app._read_server = read
    await OnexTui.load_selection(the_app)
    assert asked == []
    rows[0] = listing(item(_A, "failed"), item(_B, "passed"))
    await OnexTui.load_selection(the_app)
    assert asked == [(base, (_B,))]


def test_the_failure_time_is_not_rounded_down(state: Path, fake: _Server) -> None:
    """R5."""
    fake.models = [_B]
    first = _NOW.replace(microsecond=900_000)
    _declare(state, fake.base, failed_at=_STALE)
    assert _check(first) == [(_A, False)]
    assert _check(first + timedelta(seconds=299.5)) == []
    assert len(fake.asked) == 1
