# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask a turn socket for one agent turn (OMN-28238).

The socket is the privilege and host boundary: whoever listens (``runtime_agent_turn_command``, socket
activated as the agent's own account) runs the declared command; the waker sends a prompt and reads one JSON
line back. ``unix:<path>`` for the same host, ``tcp:<host>:<port>`` for another.
"""

from __future__ import annotations

import json
import socket

from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_turn import (
    AgentTurnError,
)

_MAX_ANSWER_BYTES = 1 << 20


class AgentTurnSocket:
    def __init__(self, address: str, *, timeout_seconds: float) -> None:
        kind, _, rest = address.partition(":")
        if kind == "unix" and rest.startswith("/"):
            self._family = socket.AF_UNIX
            self._target: str | tuple[str, int] = rest
        elif kind == "tcp" and rest.rpartition(":")[2].isdigit():
            host, _, port = rest.rpartition(":")
            self._family = socket.AF_INET
            self._target = (host, int(port))
        else:
            raise ValueError("turn_address is unix:<path> or tcp:<host>:<port>")
        self._timeout = timeout_seconds

    def run(self, prompt: str) -> str:
        chunks: list[bytes] = []
        size = 0
        try:
            with socket.socket(self._family, socket.SOCK_STREAM) as connection:
                connection.settimeout(self._timeout)
                connection.connect(self._target)
                connection.sendall(prompt.encode("utf-8"))
                connection.shutdown(socket.SHUT_WR)
                while chunk := connection.recv(65536):
                    size += len(chunk)
                    if size > _MAX_ANSWER_BYTES:
                        raise AgentTurnError("answer_too_large")
                    chunks.append(chunk)
        except TimeoutError:
            raise AgentTurnError("turn_timeout") from None
        except OSError as exc:
            raise AgentTurnError(f"turn_unreachable_{type(exc).__name__}") from None
        try:
            reply = json.loads(b"".join(chunks))
            if reply["ok"]:
                return str(reply["text"])
            raise AgentTurnError(str(reply["error"]))
        except (ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, AgentTurnError):
                raise
            raise AgentTurnError("turn_reply_unreadable") from None
