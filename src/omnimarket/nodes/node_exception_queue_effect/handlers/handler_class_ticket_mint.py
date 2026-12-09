# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Mint one child ticket for a mechanize class through the create-ticket bus route (OMN-19854).

It runs ``onex ticket create``, the CLI of the ticket write node's bus route: it publishes the create command and
prints the typed terminal. The bus and lane come from that command's own options and settings, so this handler reads
no environment. The idempotency key names the class's epic and title, so a retried mint replays the one ticket.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

LANE = "exception-queue-mechanize"
TIMEOUT_S = 120


class MintRefusedError(RuntimeError):
    """The create terminal named no ticket; the message names the typed reason only."""


def _ticket_id(stdout: str) -> str:
    for line in reversed(stdout.strip().splitlines()):
        try:
            terminal = json.loads(line)
        except ValueError:
            continue
        payload = terminal.get("payload") if isinstance(terminal, dict) else None
        result = payload.get("result") if isinstance(payload, dict) else None
        ticket_id = result.get("ticket_id") if isinstance(result, dict) else None
        if ticket_id:
            return str(ticket_id)
    return ""


class HandlerClassTicketMint:
    """``(title, description, parent epic) -> child ticket id``, minted over the bus."""

    def __init__(self, onex: str | None = None) -> None:
        self._onex = onex

    def __call__(self, title: str, description: str, parent: str) -> str:
        onex = self._onex or shutil.which("onex")
        if not onex:
            raise MintRefusedError("onex-not-found")
        key = hashlib.sha256(f"mechanize-class:{parent}:{title}".encode()).hexdigest()
        with tempfile.TemporaryDirectory() as scratch:
            body = Path(scratch) / "description.md"
            body.write_text(description, encoding="utf-8")
            done = subprocess.run(
                [
                    onex,
                    "ticket",
                    "create",
                    "--lane",
                    LANE,
                    "--title",
                    title,
                    "--parent",
                    parent,
                    "--description-file",
                    str(body),
                    "--idempotency-key",
                    key,
                ],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=TIMEOUT_S,
                check=False,
            )
        ticket_id = _ticket_id(done.stdout) if done.returncode == 0 else ""
        if not ticket_id:
            raise MintRefusedError(f"create-exit-{done.returncode}")
        return ticket_id
