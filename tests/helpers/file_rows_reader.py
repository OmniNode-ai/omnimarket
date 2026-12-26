# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A work-ledger rows reader that answers from a fixture file a test wrote (OMN-28261).

It has the signature of ``read_ledger_rows_range_via_node``. ``since`` is not applied: fixture rows carry
fixed dates, and each reader under test applies its own age rule.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError


class FileRowsReader:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path

    def __call__(
        self,
        reader: str,
        since: datetime,
        until: datetime | None = None,
        *,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
        terms: Sequence[str] = (),
    ) -> tuple[str, ...]:
        path = self.path
        if path is None:
            return ()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise LedgerRowsUnreadableError(f"reader {reader}: {exc}") from exc
        return tuple(
            line
            for line in text.splitlines()
            if (not kinds or any(f" | {kind} | " in line for kind in kinds))
            and (not terms or any(term in line for term in terms))
        )
