# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the ledger of record through the bus read command (``onex ledger query --stdin``) (OMN-25537).

A snapshot read (a tick with no earlier mirror) writes nothing but each row's text, so it asks the read node for
lines only, in pages of ``snapshot_page_size`` rows. A full page carries every row twice (the typed row with its
text twice, and the line), about four times the bytes, and at 200 rows a 6 hour window took 7 reads, each one a
process start and a bus session (OMN-28116). Where the lines cannot serve (the answer is over the node's byte bound,
or a line opens with no stamp) the same page is asked again as typed rows at the caller's page size.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import ValidationError

from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadError,
    LedgerReadTimeoutError,
    ModelLedgerRow,
    ModelLedgerRowsPage,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
# What ``onex ledger query`` prints, and exits 1, when its own bus bound passed with no answer.
_NO_ANSWER_REFUSAL = "Work-ledger read refused (TimeoutError)"
# What it prints when the node's answer is over its byte bound and was not sent.
_OVER_BOUND_REFUSAL = "against the bound of"


class _LinesUnusableError(LedgerReadError):
    """A lines-only page cannot serve this read; the typed rows can."""


def row_digest(raw_row: str) -> str:
    """The identity of a row read as its line alone, which carries no row id."""
    return "line:" + hashlib.sha256(raw_row.rstrip("\n").encode("utf-8")).hexdigest()


class BusLedgerRowsReader:
    """One typed rows query per call. A nonzero exit, an unreadable answer, an answer that is not
    ``ok`` or one that carries an error or a refusal is a LedgerReadError, never an empty page."""

    def __init__(
        self,
        command: Sequence[str],
        timeout_seconds: float,
        kinds: Sequence[str] = (),
        snapshot_page_size: int | None = None,
    ) -> None:
        if not command:
            raise LedgerReadError("the ledger read command is empty")
        self._command = list(command)
        self._timeout = timeout_seconds
        self._kinds = list(kinds)
        self._snapshot_page_size = snapshot_page_size

    def read_rows(
        self,
        *,
        since: datetime,
        cursor: str | None,
        page_size: int,
        timeout_seconds: float | None = None,
        arrived_since: datetime | None = None,
    ) -> ModelLedgerRowsPage:
        if self._snapshot_page_size is not None:
            try:
                return self._read(
                    since=since,
                    cursor=cursor,
                    page_size=self._snapshot_page_size,
                    timeout_seconds=timeout_seconds,
                    arrived_since=arrived_since,
                    lines_only=True,
                )
            except _LinesUnusableError:
                # The cursor names the last row read, so every later page is asked as typed rows too.
                self._snapshot_page_size = None
        return self._read(
            since=since,
            cursor=cursor,
            page_size=page_size,
            timeout_seconds=timeout_seconds,
            arrived_since=arrived_since,
            lines_only=False,
        )

    def _read(
        self,
        *,
        since: datetime,
        cursor: str | None,
        page_size: int,
        timeout_seconds: float | None,
        arrived_since: datetime | None,
        lines_only: bool,
    ) -> ModelLedgerRowsPage:
        request: dict[str, object] = {
            "correlation_id": str(uuid.uuid4()),
            "query": "rows",
            "since": since.astimezone(UTC).strftime(_STAMP),
            "page_size": page_size,
        }
        if arrived_since is not None:
            # The full stamp: the read node compares it with the database's own insertion time.
            request["arrived_since"] = arrived_since.astimezone(UTC).isoformat()
        if lines_only:
            request["lines_only"] = True
        if self._kinds:
            request["kinds"] = self._kinds
        if cursor is not None:
            request["cursor"] = cursor
        try:
            done = subprocess.run(
                self._command,
                input=json.dumps(request),
                capture_output=True,
                text=True,
                timeout=min(self._timeout, timeout_seconds)
                if timeout_seconds is not None
                else self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LedgerReadTimeoutError(
                f"the ledger read command did not run: {exc}"
            ) from exc
        except OSError as exc:
            raise LedgerReadError(
                f"the ledger read command did not run: {exc}"
            ) from exc
        if done.returncode != 0:
            if lines_only and _OVER_BOUND_REFUSAL in done.stderr:
                raise _LinesUnusableError(done.stderr.strip()[-300:])
            error = (
                LedgerReadTimeoutError
                if _NO_ANSWER_REFUSAL in done.stderr
                else LedgerReadError
            )
            raise error(
                f"the ledger read command exited {done.returncode}: {done.stderr.strip()[-300:]}"
            )
        return self._page(done.stdout)

    @staticmethod
    def _page(text: str) -> ModelLedgerRowsPage:
        try:
            answer = json.loads(text)
        except ValueError as exc:
            raise LedgerReadError(f"the ledger read answer is not JSON: {exc}") from exc
        if not isinstance(answer, dict):
            raise LedgerReadError("the ledger read answer is not an object")
        if answer.get("status") != "ok" or answer.get("error") or answer.get("refusal"):
            raise LedgerReadError(
                f"the ledger read answered status={answer.get('status')!r} "
                f"error={answer.get('error')!r} refusal={answer.get('refusal')!r}"
            )
        try:
            rows = tuple(
                ModelLedgerRow(
                    row_id=str(row["row_id"]),
                    row_ts=row["row_ts"],
                    raw_row=str(row["raw_row"]),
                )
                for row in answer["rows"]
            )
            if not rows:
                rows = tuple(
                    BusLedgerRowsReader._line_row(str(line))
                    for line in answer.get("lines") or ()
                )
            freshness = answer.get("freshness") or {}
            newest = freshness.get("newest_row_ts")
            return ModelLedgerRowsPage(
                rows=rows,
                next_cursor=answer.get("next_cursor"),
                record_newest_row_ts=newest,
            )
        except (KeyError, TypeError, ValidationError) as exc:
            raise LedgerReadError(
                f"the ledger read answer is malformed: {exc}"
            ) from exc

    @staticmethod
    def _line_row(line: str) -> ModelLedgerRow:
        """A row from its line: the first cell is the row's stamp."""
        try:
            stamp = datetime.strptime(line.split(" | ", 1)[0], _STAMP)
        except ValueError as exc:
            raise _LinesUnusableError(f"a line opens with no stamp: {exc}") from exc
        return ModelLedgerRow(
            row_id=row_digest(line), row_ts=stamp.replace(tzinfo=UTC), raw_row=line
        )
