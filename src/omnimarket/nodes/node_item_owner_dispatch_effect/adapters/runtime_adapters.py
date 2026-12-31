# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime backend: the ledger read and appended over the bus, the plan owner check run as its node."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryResult
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.handler_item_owner_dispatch import (
    read_window_rows,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    ModelLedgerSettings,
    ModelPlanOwnerSettings,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.protocols import (
    LedgerUnreadableError,
    PlanOwnerUnreadableError,
    RowAppendFailedError,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_MISSING = re.compile(r"^MISSING (\S+)", re.MULTILINE)
Run = Callable[..., "subprocess.CompletedProcess[str]"]


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else "no output"


class LedgerQueryRows:
    """The rows of the lookback window, one paged ``onex ledger query --stdin`` rows read per kind, as row lines."""

    def __init__(
        self,
        settings: ModelLedgerSettings,
        clock: Callable[[], datetime],
        run: Run = subprocess.run,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._run = run

    def _query(
        self, kind: str, args: list[str], *, payload: str | None = None
    ) -> ModelWorkLedgerQueryResult:
        settings = self._settings
        try:
            done = self._run(
                [*settings.query_command, *args],
                input=payload,
                capture_output=True,
                text=True,
                timeout=settings.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LedgerUnreadableError(
                f"ledger query {kind}: {type(exc).__name__}"
            ) from exc
        response = next(
            (
                line
                for line in reversed(done.stdout.splitlines())
                if line.startswith("{")
            ),
            None,
        )
        if done.returncode != 0 or response is None:
            raise LedgerUnreadableError(
                f"ledger query {kind} exited {done.returncode}: {_last_line(done.stderr or done.stdout or '')}"
            )
        try:
            answer = ModelWorkLedgerQueryResult.model_validate_json(response)
        except ValueError as exc:
            raise LedgerUnreadableError(
                f"ledger query {kind} answered an invalid result"
            ) from exc
        if answer.status != "ok" or answer.error or answer.refusal:
            raise LedgerUnreadableError(
                f"ledger query {kind} failed: {answer.error or answer.refusal or answer.status}"
            )
        return answer

    def _page(
        self, name: str, request: dict[str, object], cursor: str | None
    ) -> ModelWorkLedgerQueryResult:
        return self._query(
            name,
            ["--stdin"],
            payload=json.dumps(
                {**request, "page_size": self._settings.page_size, "cursor": cursor}
            ),
        )

    def claim_page(
        self, cursor: str | None, claims_since: str
    ) -> ModelWorkLedgerQueryResult:
        return self._page(
            "open-claims",
            {"query": "open-claims", "claims_since": claims_since},
            cursor,
        )

    def _kind(self, kind: str, since: str) -> list[str]:
        request: dict[str, object] = {"query": "rows", "kinds": [kind], "since": since}
        return read_window_rows(
            lambda cursor: self._page(kind, request, cursor), self._settings.row_limit
        )

    def read(self) -> tuple[str, ...]:
        since = (
            (self._clock() - timedelta(hours=self._settings.lookback_hours))
            .astimezone(UTC)
            .strftime(_STAMP)
        )
        lines: list[str] = []
        for kind in self._settings.kinds:
            lines.extend(self._kind(kind, since))
        return tuple(lines)


class CommandPlanOwnerMissing:
    """Runs the plan owner check node; exit 0 or 1 is an answer (its MISSING lines), anything else is unreadable."""

    def __init__(
        self, settings: ModelPlanOwnerSettings, run: Run = subprocess.run
    ) -> None:
        self._settings = settings
        self._run = run

    def read(self) -> tuple[str, ...]:
        if not self._settings.command:
            return ()
        try:
            done = self._run(
                list(self._settings.command),
                capture_output=True,
                text=True,
                timeout=self._settings.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PlanOwnerUnreadableError(
                f"plan owner check: {type(exc).__name__}"
            ) from exc
        if done.returncode not in (0, 1):
            raise PlanOwnerUnreadableError(
                f"plan owner check exited {done.returncode}: {_last_line(done.stdout or done.stderr or '')}"
            )
        return tuple(_MISSING.findall(done.stdout))


class CommandRowAppender:
    """Appends one row through the ledger append command (``onex-ledger <ledger> --append``)."""

    def __init__(
        self, settings: ModelLedgerSettings, run: Run = subprocess.run
    ) -> None:
        self._settings = settings
        self._run = run

    def append(self, row: str) -> None:
        try:
            done = self._run(
                [*self._settings.append_command, row],
                capture_output=True,
                text=True,
                timeout=self._settings.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RowAppendFailedError(f"append: {type(exc).__name__}") from exc
        if done.returncode != 0:
            raise RowAppendFailedError(
                f"append exited {done.returncode}: {_last_line(done.stderr or done.stdout or '')}"
            )


__all__ = ["CommandPlanOwnerMissing", "CommandRowAppender", "LedgerQueryRows"]
