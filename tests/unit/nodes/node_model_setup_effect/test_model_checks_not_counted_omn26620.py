# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model adds and model tests are not the customer's runs (OMN-26620 AC56).

The real ``onex`` runs here against a small model server on this machine.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

# Core no longer declares the onex launcher; the same CLI runs as a module.
_ONEX_ARGV = [sys.executable, "-m", "omnibase_core.cli.cli_commands"]
_BIN_DIR = Path(sys.executable).parent
_MODEL = "tiny-test-model"


class _Server(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def _send(self, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._send({"object": "list", "data": [{"id": _MODEL, "object": "model"}]})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self._send(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": _MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 9,
                    "completion_tokens": 4,
                    "total_tokens": 13,
                },
            }
        )


@pytest.fixture
def server() -> Iterator[str]:
    running = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()
    running.server_close()


def _onex(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "HOME": str(home),
        "ONEX_STATE_DIR": str(home / ".onex_state"),
        "PATH": os.pathsep.join((str(_BIN_DIR), "/usr/bin", "/bin")),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
    }
    return subprocess.run(
        [*_ONEX_ARGV, *args],
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )


def _sources(home: Path) -> list[str]:
    store = home / ".omninode/delegation/delegation.sqlite"
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as conn:
        return [
            str(row[0])
            for row in conn.execute("SELECT data_source FROM delegation_events")
        ]


def test_model_checks_not_counted_as_runs(tmp_path: Path, server: str) -> None:
    home = tmp_path / "home"
    home.mkdir()
    added = _onex(home, "models", "add", "local", "--url", server, "--model", _MODEL)
    assert added.returncode == 0, added.stdout + added.stderr
    tested = _onex(home, "models", "test", "local")
    assert tested.returncode == 0, tested.stdout + tested.stderr

    # The two checks are kept, typed as synthetic traffic.
    assert _sources(home) == ["experiment", "experiment"]

    usage = _onex(home, "metering")
    shown = usage.stdout + usage.stderr
    assert usage.returncode == 0, shown
    assert "No tasks yet" in shown, shown
    assert "cost_savings_usd" not in shown

    as_json = _onex(home, "metering", "--json")
    assert as_json.returncode == 0, as_json.stdout + as_json.stderr
    assert json.loads(as_json.stdout)["runs_total"] == 0, as_json.stdout


def test_usage_words_plain() -> None:
    from omnimarket.cli.cli_metering import render_text
    from omnimarket.nodes.node_metering_summary_compute.models.model_metering_summary import (
        ModelMeteringSummary,
    )

    now = datetime.now(UTC)
    summary = ModelMeteringSummary.model_validate(
        {
            "window": {"label": "all", "start": None, "end": now},
            "runs_total": 1,
            "runs_measured": 1,
            "runs_unknown_tokens": 0,
            "runs_unknown_spend": 0,
            "tokens_in": 9,
            "tokens_out": 4,
            "spend_usd": Decimal(0),
            "counterfactual_usd": None,
            "savings_usd": None,
            "baseline": None,
            "baseline_state": "unresolved",
            "reconciliation": {
                "recorded_savings_usd": Decimal("0.001"),
                "recorded_savings_runs": 1,
            },
            "by_model": [],
        }
    )
    shown = render_text(summary, Path("store.sqlite"))
    assert "cost_savings_usd" not in shown
    assert "column" not in shown
    assert "recorded when each task ran" in shown
