# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A made-up Concord list behind a stub command, and the real ledger append handler over a temporary file."""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    ModelConcordLedgerSettings,
    ModelConcordMessageRecorded,
)
from omnimarket.nodes.node_concord_ledger_effect.protocols import (
    ConcordLedgerBusError,
    ConcordLedgerUnreadableError,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    load_append_if_absent_policy,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    InMemoryLedgerAppendLock,
    LocalLedgerFile,
    ModelAppendCommandResult,
)

_PRINCIPAL = "made-up-principal"


def message(
    message_id: str,
    content: str,
    *,
    sender: str = "claude:alpha",
    recipient: str = "codex:beta",
    reply_to: str | None = None,
    task_id: str | None = None,
    created_at: str = "2026-12-30T01:00:00.000Z",
) -> dict[str, object]:
    """One record in the shape ``concord messages --json`` prints."""
    return {
        "messageId": message_id,
        "senderAgentId": sender,
        "recipientAgentId": recipient,
        "replyToMessageId": reply_to,
        "taskId": task_id,
        "createdAt": created_at,
        "content": content,
        "status": "read",
        "receipt": {"status": "read"},
    }


class Concord:
    """A stub ``concord`` command that prints the made-up list and logs what it was asked."""

    def __init__(self, folder: Path, rows: list[dict[str, object]]) -> None:
        self.rows_file = folder / "rows.json"
        self.calls_file = folder / "calls.txt"
        script = folder / "concord_stub.py"
        script.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            f"with Path({str(self.calls_file)!r}).open('a') as log:\n"
            "    log.write(' '.join(sys.argv[1:]) + '\\n')\n"
            f"rows = Path({str(self.rows_file)!r})\n"
            "if not rows.exists():\n"
            "    sys.exit('no workspace here')\n"
            "print(rows.read_text())\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        self.command = [sys.executable, str(script)]
        self.set(rows)

    def set(self, rows: list[dict[str, object]]) -> None:
        self.rows_file.write_text(json.dumps(rows))

    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines()


class _FileRunner:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.refuses_text: str | None = None

    def append(self, rows: str) -> ModelAppendCommandResult:
        if self.refuses_text is not None and self.refuses_text in rows:
            return ModelAppendCommandResult(exit_code=65)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class Ledger:
    """The ledger port over the real append handler, so append-if-absent is the host's own rule."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "ledger.md"
        self.path.write_text("")
        self.runner = _FileRunner(self.path)
        self.host = HandlerWorkLedgerAppendEffect(
            self.runner,
            LocalLedgerFile(self.path),
            "ledger",
            writer_principals=(_PRINCIPAL,),
            operator_principal="made-up-operator",
            append_lock=InMemoryLedgerAppendLock(),
            append_if_absent=load_append_if_absent_policy(),
        )
        self.events: list[ModelConcordMessageRecorded] = []
        self.lags = False
        self.writer = _PRINCIPAL
        self.unreadable = False
        self.fail_publish_at: int | None = None
        self.fail_append_at: int | None = None
        self.lose_receipt_at: int | None = None
        self.appends = 0
        self.publishes = 0

    @property
    def refuses_text(self) -> str | None:
        return self.runner.refuses_text

    @refuses_text.setter
    def refuses_text(self, value: str | None) -> None:
        self.runner.refuses_text = value

    def rows(self) -> list[str]:
        return [r for r in self.path.read_text().splitlines() if r]

    async def recorded_rows(self, _oldest_sent_at: datetime) -> tuple[str, ...]:
        if self.unreadable:
            raise ConcordLedgerUnreadableError("the ledger query gave no answer")
        return () if self.lags else tuple(self.rows())

    async def publish(self, event: ModelConcordMessageRecorded) -> None:
        self.publishes += 1
        if self.publishes == self.fail_publish_at:
            raise ConcordLedgerBusError("the bus did not take an event")
        self.events.append(event)

    async def append(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt:
        self.appends += 1
        if self.appends == self.fail_append_at:
            raise ConcordLedgerBusError("the ledger did not answer an append")
        receipt = self.host.handle(request, writer_principal=self.writer)
        if self.appends == self.lose_receipt_at:
            raise ConcordLedgerBusError("the ledger did not answer an append")
        return receipt

    @asynccontextmanager
    async def opened(
        self, _settings: ModelConcordLedgerSettings
    ) -> AsyncIterator[Ledger]:
        yield self


def overrides(concord: Concord, **more: object) -> dict[str, object]:
    return {
        "concord_command": concord.command,
        "state_root": str(concord.rows_file.parent),
        **more,
    }


NOW = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
REQUEST_ID = UUID("5b0f2a44-1f0e-4a4e-9d7a-3b1c8a2f6e11")
