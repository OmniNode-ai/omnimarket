# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Concord on this host, over its command line, as the one agent the relay registers (OMN-17427).

Every call runs the configured command, in the environment the caller injects, with
``CONCORD_AGENT_ID`` set to the relay's agent by ``env``, which Concord ranks above any session id
there. Message text is passed on stdin, never as an
argument, and no message text appears in an error: an error names the call and Concord's first
error line only.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping

from pydantic import ValidationError

from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordMessage,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_concord_inbox import (
    ConcordRecipientUnknownError,
    ConcordUnavailableError,
)

_AGENT_ID_ENV = "CONCORD_AGENT_ID"
_AGENT_KIND_ENV = "CONCORD_AGENT_KIND"
_DETAIL_CHARS = 200
_UNKNOWN_RECIPIENT = "is not registered in this workspace"
_KEY_USED = "idempotency_key was already used"


def _first_line(text: str) -> str:
    stripped = text.strip()
    return stripped.splitlines()[0][:_DETAIL_CHARS] if stripped else ""


class ConcordCli:
    """Register, drain, list and prompt through the ``concord`` command."""

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        agent_id: str,
        agent_kind: str,
        timeout: float,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._command = command
        self._agent_id = agent_id
        self._agent_kind = agent_kind
        self._timeout = timeout
        self._environ = environ

    def _run(
        self, args: list[str], stdin: str = ""
    ) -> subprocess.CompletedProcess[str]:
        identity = [
            f"{_AGENT_ID_ENV}={self._agent_id}",
            f"{_AGENT_KIND_ENV}={self._agent_kind}",
        ]
        try:
            return subprocess.run(
                ["env", *identity, *self._command, *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=None if self._environ is None else dict(self._environ),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
            raise ConcordUnavailableError(
                f"concord {' '.join(args[:2])}: {type(exc).__name__}"
            ) from None

    def _checked(self, args: list[str]) -> str:
        done = self._run(args)
        if done.returncode != 0:
            raise ConcordUnavailableError(
                f"concord {' '.join(args[:2])} exited {done.returncode}: {_first_line(done.stderr)}"
            )
        return done.stdout

    def _inbox_args(self, verb: str) -> list[str]:
        return [
            "inbox",
            verb,
            "--provider",
            self._agent_kind,
            "--agent",
            self._agent_id,
        ]

    def register(self) -> None:
        # ``register`` exits 0 and prints nothing when the folder holds no workspace.
        if self._agent_id not in self._checked(self._inbox_args("register")):
            raise ConcordUnavailableError(
                "concord inbox register did not confirm the agent: no Concord workspace here?"
            )

    def drain(self) -> None:
        self._checked([*self._inbox_args("drain"), "--format", "json"])

    def inbox(self, limit: int) -> tuple[ModelConcordMessage, ...]:
        output = self._checked(
            ["messages", "--agent", self._agent_id, "--limit", str(limit), "--json"]
        )
        try:
            rows = json.loads(output)
            if not isinstance(rows, list):
                raise ValueError("not a list")
            return tuple(ModelConcordMessage.model_validate(row) for row in rows)
        except (ValueError, ValidationError):
            raise ConcordUnavailableError(
                "concord messages did not answer with a message list"
            ) from None

    def message_list(self, limit: int) -> tuple[dict[str, object], ...]:
        """The newest ``limit`` messages of every agent, as records; marks nothing (OMN-28762)."""
        output = self._checked(["messages", "--limit", str(limit), "--json"])
        try:
            rows = json.loads(output)
        except ValueError:
            rows = None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ConcordUnavailableError(
                "concord messages did not answer with a message list"
            )
        return tuple(rows)

    def prompt(self, *, to: str, content: str, idempotency_key: str) -> None:
        payload = {
            "operation": "prompt",
            "to_agent_id": to,
            "content": content,
            "idempotency_key": idempotency_key,
            "expects_reply": False,
        }
        done = self._run(
            [
                "work",
                "update",
                "--agent",
                self._agent_id,
                "--kind",
                self._agent_kind,
                "--json",
                "-",
            ],
            json.dumps(payload),
        )
        if done.returncode == 0:
            return
        detail = _first_line(done.stderr) or _first_line(done.stdout)
        if _KEY_USED in done.stdout + done.stderr:
            return
        if _UNKNOWN_RECIPIENT in done.stdout + done.stderr:
            raise ConcordRecipientUnknownError(f"concord holds no agent {to}")
        raise ConcordUnavailableError(
            f"concord work update exited {done.returncode}: {detail}"
        )
