# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f10, items 1-3: what `onex models add` says when it fails.

A customer-path run (the released onex with the A23 worktrees) found:

1. A key the provider refuses while listing its models printed
   ``Error: PROVIDER_AUTH_FAILED (HTTP 401): openai_compatible refused that key ...``:
   an internal code, the raw provider id and an "Error:" prefix (also 402 and 403).
2. A failed test delegation (429, 500, an unreadable answer, an empty answer, no server)
   printed "the test delegation exited with status 1" and never the cause.
3. An add stopped during its test (SIGTERM from ``timeout``, SIGHUP, Ctrl-C) left the key
   saved as "set up, not tested yet"; a slow provider showed nothing for 90+ s.

Failure modes each test catches: an internal code or raw id on the screen (F1); the cause of a
failed test not named (F2); a key left behind when the add is stopped (F3); a test with no
bound or no waiting line (F4). The provider is a fake on 127.0.0.1; HOME is a temp folder.
"""

from __future__ import annotations

import http.server
import json
import os
import select
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.onex_cli import ONEX_ARGV

pytestmark = pytest.mark.unit

KEY = "sk-test-edge-0000"
MODEL = "edge-test-model"
ONEX = ONEX_ARGV
INTERNAL = (
    "Error:",
    "PROVIDER_",
    "HTTP 40",
    "openai_compatible refused",
    "fake provider answers",
    "exited with status",
    "returned_to_caller",
    "byok-",
    "rung",
    "tenant",
    "Traceback",
    "openai_compatible's",
)


def _completion(content: str) -> bytes:
    return json.dumps(
        {
            "id": "chatcmpl-f10",
            "object": "chat.completion",
            "created": 1,
            "model": MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11},
        }
    ).encode()


class _Fake(http.server.ThreadingHTTPServer):
    daemon_threads = True
    mode = "ok"
    release = threading.Event()


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Fake

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int) -> None:
        body = {
            "error": {
                "message": f"fake provider answers {status}",
                "code": f"fake_{status}",
            }
        }
        self._send(status, json.dumps(body).encode())

    def do_GET(self) -> None:
        mode = self.server.mode
        # The model list answers the mode; any other GET (a health check) answers 200.
        if self.path.rstrip("/").endswith("/models") and mode in (
            "401",
            "402",
            "403",
            "429",
            "500",
        ):
            self._error(int(mode))
            return
        self._send(
            200,
            json.dumps(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL,
                            "object": "model",
                            "created": 1,
                            "owned_by": "edge",
                        }
                    ],
                }
            ).encode(),
        )

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        mode = self.server.mode
        if mode == "slow":
            self.server.release.wait(120)
            self._send(200, _completion("hello"))
        elif mode == "garbage":
            self._send(200, b"this is not json <<<garbage>>>", "text/plain")
        elif mode == "empty":
            self._send(200, _completion(""))
        elif mode in ("401", "402", "403", "429", "500"):
            self._error(int(mode))
        else:
            self._send(200, _completion("hello"))


@pytest.fixture
def fake() -> Iterator[_Fake]:
    server = _Fake(("127.0.0.1", 0), _Handler)
    server.release = threading.Event()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


def _env(home: Path) -> dict[str, str]:
    """A customer's environment: no variable another test in this run may have set."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ")}
    env["HOME"] = str(home)
    # The locked omnibase_core in this repo's venv lists onex models only with the
    # switch on (tests/conftest.py sets it the same way); a customer's core lists it.
    env["ONEX_CLI_SHOW_ALL_COMMANDS"] = "1"
    return env


def _add(home: Path, url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*ONEX, "models", "add", "openai_compatible", "--url", url, "--model", MODEL],
        input=KEY + "\n",
        capture_output=True,
        text=True,
        env=_env(home),
        cwd=home,
        timeout=170,
        check=False,
    )


def _key_files(home: Path) -> list[str]:
    found = []
    for path in home.rglob("*"):
        if path.is_file() and b"sk-test-edge" in path.read_bytes():
            found.append(str(path))
    return found


def _assert_plain(said: str) -> None:
    for word in INTERNAL:
        assert word not in said, (word, said)


REFUSED = {
    "401": "OpenAI-Compatible refused this key. Nothing was saved. Copy the whole key from "
    "the provider's key page, then run onex models add openai_compatible again.",
    "402": "OpenAI-Compatible says this account has no credit. Nothing was saved. Add "
    "credit with the provider, then run onex models add openai_compatible again.",
    "403": "OpenAI-Compatible refused this account. Nothing was saved. Check the account "
    "with the provider, then run onex models add openai_compatible again.",
}


@pytest.mark.parametrize("mode", sorted(REFUSED))
def test_item1_a_refused_key_is_one_plain_line(
    mode: str, fake: _Fake, tmp_path: Path
) -> None:
    fake.mode = mode
    done = _add(tmp_path, f"http://127.0.0.1:{fake.server_port}")
    said = done.stdout + done.stderr
    assert done.returncode == 1, said
    assert REFUSED[mode] in said, said
    _assert_plain(said)
    assert _key_files(tmp_path) == []


FAILED = {
    "429": (
        "OpenAI-Compatible is limiting requests right now (rate limited).",
        "Nothing was saved. Wait a minute, then run onex models add openai_compatible again.",
    ),
    "500": (
        "OpenAI-Compatible had an error on its side.",
        "Nothing was saved. Wait a while, then run onex models add openai_compatible again.",
    ),
    "garbage": (
        "OpenAI-Compatible sent an answer onex could not read.",
        "Nothing was saved. Fix it, then run onex models add openai_compatible again.",
    ),
    "empty": (
        "the model answered with nothing.",
        "Nothing was saved. Fix it, then run onex models add openai_compatible again.",
    ),
    "nosrv": (
        "onex could not reach http://127.0.0.1:9.",
        "Nothing was saved. Fix it, then run onex models add openai_compatible again.",
    ),
}


@pytest.mark.parametrize("mode", sorted(FAILED))
def test_item2_a_failed_test_names_its_cause(
    mode: str, fake: _Fake, tmp_path: Path
) -> None:
    fake.mode = mode
    url = (
        "http://127.0.0.1:9"
        if mode == "nosrv"
        else f"http://127.0.0.1:{fake.server_port}"
    )
    done = _add(tmp_path, url)
    said = done.stdout + done.stderr
    assert done.returncode == 1, said
    cause, closing = FAILED[mode]
    assert f"✗ {MODEL}: {cause}" in said, said
    assert closing in said, said
    _assert_plain(said)
    assert _key_files(tmp_path) == []


@pytest.fixture
def _no_signal_ignored() -> Iterator[None]:
    """A test run started with ``nohup … &`` ignores two of them, so the program that it
    starts ignores them too, as it should."""
    ignored = [
        each
        for each in (signal.SIGINT, signal.SIGHUP)
        if signal.getsignal(each) is signal.SIG_IGN
    ]
    for each in ignored:
        signal.signal(each, signal.SIG_DFL)
    yield
    for each in ignored:
        signal.signal(each, signal.SIG_IGN)


@pytest.mark.usefixtures("_no_signal_ignored")
@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_item3_an_add_stopped_during_its_test_keeps_nothing(
    sig: str, fake: _Fake, tmp_path: Path
) -> None:
    fake.mode = "slow"
    proc = subprocess.Popen(
        [
            *ONEX,
            "models",
            "add",
            "openai_compatible",
            "--url",
            f"http://127.0.0.1:{fake.server_port}",
            "--model",
            MODEL,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=_env(tmp_path),
        cwd=tmp_path,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(KEY + "\n")
    proc.stdin.close()
    seen = ""
    deadline = time.monotonic() + 90
    while "Waiting for" not in seen and time.monotonic() < deadline:
        ready, _, _ = select.select([proc.stdout], [], [], 1)
        if ready:
            line = proc.stdout.readline()
            if not line:
                break
            seen += line
    assert f"Waiting for {MODEL} to answer (up to " in seen, seen
    time.sleep(2)  # the test delegation is running now
    proc.send_signal(getattr(signal, sig))
    rest = proc.stdout.read()
    proc.wait(timeout=60)
    said = seen + rest
    assert proc.returncode != 0, said
    assert "Nothing was saved." in said, said
    _assert_plain(said)
    listed = subprocess.run(
        [*ONEX, "models", "list"],
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        cwd=tmp_path,
        timeout=60,
        check=False,
    ).stdout
    line = next(
        row for row in listed.splitlines() if row.startswith("OpenAI-Compatible")
    )
    assert "not set up" in line, listed
    assert _key_files(tmp_path) == []


def test_item3_a_slow_test_is_bounded_and_said_plainly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.models_test_output import model_test_words
    from omnimarket.nodes.node_model_setup_effect.handlers import (
        handler_model_setup as setup,
    )
    from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
        ModelModelTestResult,
    )

    assert setup._TEST_TIMEOUT_S <= 90  # the customer never waits longer than this
    sleeper = tmp_path / "onex"
    sleeper.write_text("#!/bin/sh\nsleep 30\n")
    sleeper.chmod(0o700)
    monkeypatch.setattr(setup, "_onex_executable", lambda: str(sleeper))
    monkeypatch.setattr(setup, "_TEST_TIMEOUT_S", 1)
    code, out, err = setup.run_pinned_delegation("byok-openai-compatible")
    reason = setup._failure_reason(out, err, code)
    result = ModelModelTestResult(
        provider="openai_compatible",
        status="failed",
        tested_at="2026-12-06T00:00:00+00:00",
        model=MODEL,
        reason=reason,
    )
    words = model_test_words(result, headline=True, saved=False)
    assert words == "OpenAI-Compatible did not answer within 1 s.", words
