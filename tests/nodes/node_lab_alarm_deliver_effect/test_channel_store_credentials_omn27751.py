# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The python lab-alarm sender reads its Slack credential from the settings store by reference (OMN-27751).

The env file holds only the store identity. The store is a loopback HTTP server speaking the two calls the adapter
makes; Slack is the injected HTTP function.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromSlackApi,
)

pytestmark = pytest.mark.unit

_STORED = {"SLACK_BOT_TOKEN": "fake-bot-token", "SLACK_CHANNEL_ID": "C0STORE"}


class _Store(BaseHTTPRequestHandler):
    held: dict[str, str] = {}
    reads: list[tuple[str, str]] = []

    def _answer(self, status: int, body: dict[str, object]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self._answer(200, {"accessToken": "fake-access", "expiresIn": 300})

    def do_GET(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        name = url.path.rsplit("/", 1)[1]
        folder = urllib.parse.parse_qs(url.query)["secretPath"][0]
        self.reads.append((folder, name))
        if name not in self.held:
            self._answer(404, {})
            return
        self._answer(200, {"secret": {"secretValue": self.held[name]}})

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def store() -> Iterator[tuple[str, type[_Store]]]:
    handler = type("_Held", (_Store,), {"held": dict(_STORED), "reads": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", handler
    finally:
        server.shutdown()
        server.server_close()


def _identity_only_home(home: Path, address: str) -> dict[str, str]:
    env_file = home / ".omnibase" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(
        f"INFISICAL_ADDR={address}\n"
        "INFISICAL_PROJECT_ID=00000000-0000-4000-8000-000000000001\n"
        "INFISICAL_ENVIRONMENT_SLUG=dev\n"
        "INFISICAL_CLIENT_ID=fake-id\n"
        "INFISICAL_CLIENT_SECRET=***REDACTED***",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    return {"HOME": str(home), "OMNIBASE_OPERATOR_ENV_FILE": str(env_file)}


def _slack(seen: list[tuple[str, dict[str, object]]]):
    def call(
        url: str, body: bytes, headers: Mapping[str, str], timeout_s: int
    ) -> tuple[int, bytes]:
        seen.append((headers["Authorization"], json.loads(body)))
        return 200, b'{"ok": true, "ts": "1764629400.000100"}'

    return call


def test_an_identity_only_env_file_posts_with_the_stored_credentials(
    tmp_path: Path, store: tuple[str, type[_Store]]
) -> None:
    address, held = store
    seen: list[tuple[str, dict[str, object]]] = []
    channel = ChannelFromSlackApi(
        5, environ=_identity_only_home(tmp_path, address), http=_slack(seen)
    )

    receipt = channel.send(category="lab-alarm", text="digest")

    assert (receipt.delivered, receipt.message_ref) == (True, "1764629400.000100")
    assert seen == [("Bearer fake-bot-token", {"channel": "C0STORE", "text": "digest"})]
    assert sorted(held.reads) == [
        ("/shared/env", "SLACK_BOT_TOKEN"),
        ("/shared/env", "SLACK_CHANNEL_ID"),
    ]


def test_a_store_holding_neither_name_is_a_typed_failed_receipt(
    tmp_path: Path, store: tuple[str, type[_Store]]
) -> None:
    address, held = store
    held.held.clear()
    channel = ChannelFromSlackApi(
        5, environ=_identity_only_home(tmp_path, address), http=_slack([])
    )

    receipt = channel.send(category="lab-alarm", text="digest")

    assert receipt.delivered is False
    assert "SLACK_BOT_TOKEN and SLACK_CHANNEL_ID is not resolvable" in (
        receipt.failure or ""
    )
