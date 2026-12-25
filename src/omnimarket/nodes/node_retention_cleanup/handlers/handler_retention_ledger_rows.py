# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the unit file names a work-ledger row cites, read through the bus rows loader."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Protocol

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_references import (
    HandlerRetentionReferences,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionEntry,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_ledger_rows import (
    ModelRetentionLedgerRowsRequest,
    ModelRetentionLedgerRowsResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_references import (
    ModelRetentionReferencesRequest,
    ModelRetentionReferencesResult,
)

# One read over 83 days took longer than the store lets an answer age and was refused as stale; 21 days answered (2026-12-22).
_PIECE = dt.timedelta(days=7)
_ROW_TOKEN = re.compile(r"[A-Za-z0-9_.-]+")


class ProtocolRowsReader(Protocol):
    """The bus rows loader's history-range read (``read_ledger_rows_range_via_node``)."""

    def __call__(
        self, reader: str, since: dt.datetime, until: dt.datetime | None = None
    ) -> tuple[str, ...]: ...


class HandlerRetentionLedgerRows:
    """Find the unit file names the bus rows loader's rows cite.

    Reads rows from a day before the oldest file to ``now``, a week at a time (OMN-28189); an
    unanswered read returns an error and no names, so the caller removes nothing.
    """

    def __init__(self, rows_reader: ProtocolRowsReader | None = None) -> None:
        self._rows_reader = rows_reader

    def handle(
        self, request: ModelRetentionLedgerRowsRequest
    ) -> ModelRetentionLedgerRowsResult:
        files = [Path(file) for file in request.files]
        names = {file.name for file in files}
        if not request.reader or not names:
            return ModelRetentionLedgerRowsResult()
        rows_reader = self._rows_reader or read_ledger_rows_range_via_node
        try:
            oldest = min(file.lstat().st_mtime for file in files)
            since = dt.datetime.fromtimestamp(oldest, dt.UTC) - dt.timedelta(days=1)
            cited: set[str] = set()
            while since < request.now:
                until = min(since + _PIECE, request.now)
                for row in rows_reader(request.reader, since, until):
                    cited |= names.intersection(_ROW_TOKEN.findall(row))
                since = until
        except (LedgerRowsUnreadableError, OSError) as exc:
            return ModelRetentionLedgerRowsResult(error=f"ledger rows reader: {exc}")
        return ModelRetentionLedgerRowsResult(cited_names=frozenset(cited))

    def cited_names(
        self, entry: FileRetentionEntry, files: list[Path], now: dt.datetime
    ) -> tuple[frozenset[str], ModelRetentionReferencesResult | None, str]:
        """Return (cited names, reference reader snapshot, error) for one retention entry."""
        references = None
        if entry.reference_paths:
            try:
                references = HandlerRetentionReferences().handle(
                    ModelRetentionReferencesRequest(
                        patterns=entry.reference_paths,
                        names=tuple(file.name for file in files),
                    )
                )
            except OSError as exc:
                return frozenset(), None, f"reference readers: {exc}"
        rows = self.handle(
            ModelRetentionLedgerRowsRequest(
                reader=entry.ledger_rows_reader,
                files=tuple(str(file) for file in files),
                now=now,
            )
        )
        cited = rows.cited_names | (
            references.cited_names if references else frozenset()
        )
        return frozenset(cited), references, rows.error
