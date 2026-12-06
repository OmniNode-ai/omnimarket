# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f9, item 2: a file with no bytes never breaks first run.

sqlite3.connect and ``touch`` leave a 0-byte delegation.sqlite until the tables are written,
so a first `onex models add` that stopped early, or a reader that arrived in that moment,
met a "damaged" file on a machine that had never held a key.

Failure modes: a fresh HOME `onex models add` fails (F1); an empty file on a fresh HOME
breaks `onex models add` (F2); `secret list` and the readers call an empty first-run file
damage (F3); a file that emptied after keys were stored reads as "no keys" (F4).
Runs the real add against a real server on 127.0.0.1 in a child process with its own HOME.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(240)]

KEY = "sk-test-edge-0000"
MODEL = "edge-test-model"
UNREADABLE = "could not read its settings file"

_CHILD = f"""
import sys
from click.testing import CliRunner
from omnimarket.cli.cli_secret import models_group, secret_group
which, *args = sys.argv[1:]
group = models_group if which == "models" else secret_group
done = CliRunner().invoke(group, args, input="{KEY}")
print(done.output)
sys.exit(done.exit_code)
"""


class _Provider(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._send(
                200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]}
            )
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self._send(401, {"error": {"message": "Invalid API key"}})
            return
        self._send(
            200,
            {
                "id": "c1",
                "object": "chat.completion",
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "hello"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 9,
                    "completion_tokens": 2,
                    "total_tokens": 11,
                },
            },
        )

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def provider() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _onex(home: Path, which: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-c", _CHILD, which, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=200,
        check=False,
    )


def _store(home: Path) -> Path:
    return home / ".omninode" / "delegation" / "delegation.sqlite"


def _add(home: Path, url: str) -> subprocess.CompletedProcess[str]:
    return _onex(
        home, "models", "add", "openai_compatible", "--url", url, "--model", MODEL
    )


def test_a_fresh_home_models_add_succeeds(tmp_path: Path, provider: str) -> None:
    done = _add(tmp_path, provider)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Saved your OpenAI-compatible key" in done.stdout
    assert _store(tmp_path).stat().st_size > 0


def test_an_empty_file_on_a_fresh_home_does_not_break_models_add(
    tmp_path: Path, provider: str
) -> None:
    _store(tmp_path).parent.mkdir(parents=True)
    _store(tmp_path).write_bytes(b"")
    done = _add(tmp_path, provider)
    assert done.returncode == 0, done.stdout + done.stderr
    assert UNREADABLE not in done.stdout
    assert "Saved your OpenAI-compatible key" in done.stdout
    assert _store(tmp_path).stat().st_size > 0


def test_an_empty_file_on_a_fresh_home_reads_as_no_providers(tmp_path: Path) -> None:
    _store(tmp_path).parent.mkdir(parents=True)
    _store(tmp_path).write_bytes(b"")
    for which, args in (("secret", ("list",)), ("models", ("list", "--json"))):
        done = _onex(tmp_path, which, *args)
        assert UNREADABLE not in done.stdout + done.stderr, (which, done.stdout)
        assert "Traceback" not in done.stderr, done.stderr
        assert done.returncode == 0, (which, done.stdout + done.stderr)


def test_an_emptied_file_that_held_keys_is_still_damage(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.parent.mkdir(parents=True)
    store.write_bytes(b"")
    (store.parent / "model_tests.json").write_text(
        json.dumps(
            {"openai": {"provider": "openai", "tested_at": "2026-12-05T00:00:00+00:00"}}
        ),
        encoding="utf-8",
    )
    done = _onex(tmp_path, "secret", "list")
    assert done.returncode != 0
    assert UNREADABLE in done.stdout
    assert store.stat().st_size == 0  # nothing was written over what may be recovered
