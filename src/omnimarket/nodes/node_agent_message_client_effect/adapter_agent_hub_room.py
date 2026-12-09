# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An Agent Hub room on this host, over its local HTTP API (the relay pilot, OMN-26583).

Only a loopback hub is accepted: the pilot keeps the hub bound to 127.0.0.1 and the relay never
reaches a hub on another machine. The hub's token is read from its file and sent only as the
bearer header to that loopback address; it is never printed or logged.
"""

from __future__ import annotations

import ipaddress
import json
import urllib.parse
import urllib.request
from pathlib import Path

from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay import (
    AgentHubRelayRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRoomPage,
)

_PAGE_LIMIT = 100
_TIMEOUT_S = 15.0


def loopback_base_url(raw: str) -> str:
    """The hub's base URL, refused unless it is plain http to a loopback address."""
    parsed = urllib.parse.urlsplit(raw.strip())
    host = parsed.hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if parsed.scheme != "http" or not loopback or parsed.path not in ("", "/"):
        raise AgentHubRelayRefusalError(
            f"{raw!r} is not a loopback hub address such as http://127.0.0.1:18790"
        )
    return f"http://{parsed.netloc}"


class AgentHubRoomHttp:
    """Reads and posts room messages through the hub's /api/messages endpoint."""

    def __init__(self, base_url: str, token_file: Path) -> None:
        self._base = loopback_base_url(base_url)
        try:
            self._token = token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise AgentHubRelayRefusalError(
                f"cannot read the hub token file {token_file}: {exc.strerror}"
            ) from None
        if not self._token:
            raise AgentHubRelayRefusalError(f"the hub token file {token_file} is empty")

    def _call(self, method: str, path: str, body: dict[str, object] | None) -> object:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"{self._base}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        with (
            urllib.request.urlopen(  # no-contract-check: loopback-only Agent Hub adapter (OMN-26583); the hub is a local process with no contract transport
                request, timeout=_TIMEOUT_S
            ) as response
        ):
            return json.load(response)

    def read_after(self, channel: str, since_seq: int | None) -> ModelAgentHubRoomPage:
        query = {"channel": channel, "limit": str(_PAGE_LIMIT), "mark_read": "false"}
        if since_seq is not None:
            query["since_seq"] = str(since_seq)
        payload = self._call(
            "GET", f"/api/messages?{urllib.parse.urlencode(query)}", None
        )
        return ModelAgentHubRoomPage.model_validate(payload)

    def post(self, channel: str, sender: str, body: str) -> int:
        payload = self._call(
            "POST",
            "/api/messages",
            {"channel": channel, "sender": sender, "body": body},
        )
        if isinstance(payload, dict):
            message = payload.get("message", payload)
            if isinstance(message, dict) and isinstance(message.get("seq"), int):
                return int(message["seq"])
        raise AgentHubRelayRefusalError(
            "the hub answered the post without a message sequence number"
        )
