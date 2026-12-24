# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC198: what ``onex delegate`` reads before it asks the model.

A run on a Mac spent 1.6 s of its start on YAML files, most of it because the same
large files were read many times with the slow reader of PyYAML. This runs the real
command in an empty home against a stand-in model, and adds up what omnimarket's own
code still reads that way until the request arrives.

What it catches: a large file that is read with ``yaml.safe_load`` on the way to the
model, or a small one that is read again and again.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

__all__ = ["pytestmark"]

pytestmark = pytest.mark.e2e

#: How much may still be read the slow way before the model is asked. It was 2,000 kB.
SLOW_KB_ALLOWED = 600

ANSWER = "### ANSWER\nThe function adds two numbers and returns the sum of both.\n"
TASK = "What does this function do? def add(a, b): return a + b"

#: Python loads this module by itself in every process of the run.
NOTES_EACH_SLOW_READ = """
import os, sys, time
import yaml

_real = yaml.load


def _noted(stream, Loader):
    text = stream if isinstance(stream, (str, bytes)) else stream.read()
    if Loader is yaml.SafeLoader:
        caller = sys._getframe(1)
        while "/yaml/" in caller.f_code.co_filename or caller.f_code.co_filename == __file__:
            caller = caller.f_back
        name = caller.f_code.co_filename
        if "/src/omnimarket/" in name:
            line = f"{time.time()}\\t{len(text)}\\t{name.rsplit('/src/omnimarket/', 1)[1]}\\n"
            with open(os.environ["ONEX_TEST_NOTES"], "a", encoding="utf-8") as notes:
                notes.write(line)
    return _real(text, Loader)


yaml.load = _noted
"""


@pytest.fixture
def model() -> Iterator[tuple[str, list[float]]]:
    """A stand-in model server, and when each request reached it."""
    asked: list[float] = []

    class Server(BaseHTTPRequestHandler):
        def _reply(self, body: dict[str, object]) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._reply({"object": "list", "data": [{"id": "house-model:8b"}]})

        def do_POST(self) -> None:
            asked.append(time.time())
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            message = {"role": "assistant", "content": ANSWER}
            self._reply(
                {
                    "id": "answer",
                    "object": "chat.completion",
                    "model": "house-model:8b",
                    "choices": [
                        {"index": 0, "finish_reason": "stop", "message": message}
                    ],
                    "usage": {
                        "prompt_tokens": 9,
                        "completion_tokens": 15,
                        "total_tokens": 24,
                    },
                }
            )

        def log_message(self, *_: object) -> None:
            """Keep the test output quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()


def test_ac198_a_task_reads_little_the_slow_way_before_the_model_is_asked(
    tmp_path: Path, model: tuple[str, list[float]]
) -> None:
    url, asked = model
    home, notes, tool = tmp_path / "home", tmp_path / "notes.txt", tmp_path / "tool"
    home.mkdir()
    tool.mkdir()
    (tool / "sitecustomize.py").write_text(NOTES_EACH_SLOW_READ, encoding="utf-8")
    source = Path(__file__).resolve().parents[2] / "src"
    environment = {
        "HOME": str(home),
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
        "ONEX_EMIT_EFFECT_SPOOL_DIR": str(tmp_path / "events"),
        "PYTHONPATH": os.pathsep.join([str(tool), str(source)]),
        "ONEX_TEST_NOTES": str(notes),
    }

    def onex(*words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_onex_sign_in_effect.launcher",
                *words,
            ],
            env=environment,
            cwd=home,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
        )

    added = onex("models", "add", "local", "--url", url, "--model", "house-model:8b")
    assert added.returncode == 0, added.stderr[-2000:]
    asked.clear()
    notes.write_text("", encoding="utf-8")

    done = onex("delegate", TASK, "--json")

    assert done.returncode == 0, done.stderr[-2000:]
    assert asked, "the model was never asked"
    slow: Counter[str] = Counter()
    for line in notes.read_text(encoding="utf-8").splitlines():
        when, size, name = line.split("\t")
        if float(when) <= asked[0]:
            slow[name] += int(size) / 1000
    assert slow, "the notes are empty: this test no longer sees the reads"
    total = sum(slow.values())
    largest = ", ".join(f"{name} {kb:.0f} kB" for name, kb in slow.most_common(6))
    assert total <= SLOW_KB_ALLOWED, f"{total:.0f} kB: {largest}"
