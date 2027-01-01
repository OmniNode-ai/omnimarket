# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22675: the AC3 read command bounds the latency and refuses an empty answer, and the oracle comparison ignores tie order."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_omn22675_savings_unpriced_single_pass_real_postgres import _comparable

_CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-22675.yaml"
_BOUND_S = 5


def _integration_proof_command() -> str:
    contract = yaml.safe_load(_CONTRACT.read_text("utf-8"))
    (item,) = (
        d
        for d in contract["dod_evidence"]
        if d["id"] == "dod-omn22675-integration-proof"
    )
    return str(item["checks"][0]["check_value"])


_ONE_ROW = json.dumps({"rows": [{"tenant_id": "t"}]})
_NO_ROWS = json.dumps({"rows": []})


def _verdict(reply: str, body: str = _ONE_ROW) -> int:
    """Run the check's decision stage on a curl reply: body, then ``<code> <seconds>``."""
    command = _integration_proof_command()
    found = re.search(r"\| (python3 -c '[^']*')\)\" = (\S+)$", command)
    assert found, "the command decides on more than the http code"
    decide, expected = found.groups()
    said = subprocess.run(
        ["sh", "-c", decide],
        input=f"{body}\n{reply.strip()}",
        text=True,
        check=False,
        capture_output=True,
    ).stdout.strip()
    return 0 if said == expected else 1


@contextmanager
def _exposure(status: int, body: str) -> Iterator[str]:
    """A local stand-in for the projection API that gives one fixed answer."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run_the_ac3_command(status: int, body: str) -> int:
    """Run the whole check, curl included, against a stub exposure."""
    with _exposure(status, body) as url:
        return subprocess.run(
            ["sh", "-c", _integration_proof_command()],
            env={**os.environ, "DEV_PROJECTION_API_URL": url, "no_proxy": "*"},
            check=False,
            capture_output=True,
        ).returncode


@pytest.mark.parametrize("reply", ["200 0.8\n", "200 4.99\n"])
def test_golden_a_fast_answer_passes_the_ac3_command(reply: str) -> None:
    assert _verdict(reply) == 0


@pytest.mark.parametrize("reply", ["200 8.0\n", "200 5.0\n", "503 0.2\n"])
def test_error_a_slow_or_failed_answer_fails_the_ac3_command(reply: str) -> None:
    assert _verdict(reply) != 0


def test_golden_the_ac3_command_passes_an_exposure_that_serves_a_row() -> None:
    assert _run_the_ac3_command(200, _ONE_ROW) == 0


@pytest.mark.parametrize("body", [_NO_ROWS, "{}", "", "<html></html>"])
def test_error_the_ac3_command_fails_a_fast_200_with_no_row(body: str) -> None:
    assert _run_the_ac3_command(200, body) != 0


def test_the_ac3_command_measures_the_time_the_read_took() -> None:
    command = _integration_proof_command()
    assert "%{time_total}" in command
    assert f"< {_BOUND_S}" in command


def _row(sessions: Any) -> dict[str, Any]:
    return {"tenant_id": "t", "session_count": 2, "sessions": sessions}


def test_golden_tied_sessions_in_another_order_compare_equal() -> None:
    a = [{"session_id": "s-1", "cost": 1}, {"session_id": "s-2", "cost": 2}]
    assert _comparable(_row(a)) == _comparable(_row(list(reversed(a))))


def test_golden_a_json_text_array_compares_with_the_decoded_one() -> None:
    a = [{"session_id": "s-1"}, {"session_id": "s-2"}]
    text = '[{"session_id": "s-2"}, {"session_id": "s-1"}]'
    assert _comparable(_row(text)) == _comparable(_row(a))


def test_error_a_changed_session_value_still_compares_unequal() -> None:
    a = [{"session_id": "s-1", "cost": 1}, {"session_id": "s-2", "cost": 2}]
    b = [{"session_id": "s-1", "cost": 1}, {"session_id": "s-2", "cost": 3}]
    assert _comparable(_row(a)) != _comparable(_row(b))


def test_error_a_missing_session_still_compares_unequal() -> None:
    a = [{"session_id": "s-1"}, {"session_id": "s-2"}]
    assert _comparable(_row(a)) != _comparable(_row(a[:1]))
