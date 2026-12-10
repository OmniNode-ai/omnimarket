# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the unit file names a work-ledger row cites, read through the bus rows loader."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Protocol

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_references import (
    HandlerRetentionReferences,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionEntry,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_references import (
    ModelRetentionReferencesRequest,
    ModelRetentionReferencesResult,
)

_ROW_TOKEN = re.compile(r"[A-Za-z0-9_.-]+")


class ProtocolRowsReader(Protocol):
    """The bus rows loader's history-range read (``read_ledger_rows_range_via_node``)."""

    def __call__(
        self, reader: str, since: dt.datetime, until: dt.datetime | None = None
    ) -> tuple[str, ...]: ...


def cited_in_ledger_rows(
    rows_reader: ProtocolRowsReader,
    reader: str,
    files: list[Path],
    now: dt.datetime,
) -> tuple[frozenset[str], str]:
    """Return (cited names, error): rows from a day before the oldest file to now."""
    names = {file.name for file in files}
    if not reader or not names:
        return frozenset(), ""
    try:
        oldest = min(file.lstat().st_mtime for file in files)
        since = dt.datetime.fromtimestamp(oldest, dt.UTC) - dt.timedelta(days=1)
        rows = rows_reader(reader, since, now)
    except (LedgerRowsUnreadableError, OSError) as exc:
        return frozenset(), f"ledger rows reader: {exc}"
    cited = {n for row in rows for n in names.intersection(_ROW_TOKEN.findall(row))}
    return frozenset(cited), ""


def cited_names(
    entry: FileRetentionEntry,
    files: list[Path],
    now: dt.datetime,
    rows_reader: ProtocolRowsReader,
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
    rows, error = cited_in_ledger_rows(
        rows_reader, entry.ledger_rows_reader, files, now
    )
    cited = rows | (references.cited_names if references else frozenset())
    return frozenset(cited), references, error
