# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner reads of a pass that holds only the last hours of the ledger: every open CLAIM is added from the state table (OMN-19998).

A pass writes the ledger rows of its selection window to a file, and the claim store replays that file. A lane whose CLAIM is
older than the window and that is still at work has no CLAIM row in it, so its ticket reads as free and a second worker is
placed on it. The ledger node keeps the open CLAIMs in a table of its own; this reader asks it for them, each with the time
of its lane's newest row, and adds them to what the file holds. An unread table owns every row, like an unread file.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

from .local_lab_fill_adapters import (
    LAB_FILL_PORTS_READER,
    LAB_FILL_PORTS_WINDOW_HOURS,
    LocalOwnerReader,
)
from .protocol_lab_fill_effect import LabFillClaimFacts

_OPEN = "OPEN-CLAIM "
_HEADING = "open-claims "
_TICKET = re.compile(r"OMN-[0-9]+")
_PR = re.compile(r"[A-Za-z0-9_./-]+#[0-9]+")


def open_claims_of(lines: Sequence[str]) -> list[dict[str, str]]:
    """One record per lane and subject (a ticket, or ``repo#number``) of the node's open-claims answer."""
    if not any(line.startswith(_HEADING) for line in lines):
        raise LedgerReadError("the open-claims answer has no heading line")
    found: list[dict[str, str]] = []
    for line in lines:
        if not line.startswith(_OPEN):
            continue
        cells = dict(word.split("=", 1) for word in line.split() if "=" in word)
        subjects = set(_TICKET.findall(cells.get("ticket", "")))
        subjects |= {
            pr.lower().split("/")[-1] for pr in _PR.findall(cells.get("pr", ""))
        }
        found.extend(
            {
                "lane": cells.get("lane", ""),
                "subject": subject,
                "when": cells.get("newest-row", ""),
            }
            for subject in sorted(subjects)
        )
    return found


class StateTableOwnerReader(LocalOwnerReader):
    """``LocalOwnerReader`` with the open CLAIMs of the ledger's state table added to the file's."""

    def __init__(
        self, rows: ProtocolLedgerRowsReader, obi_home: str | None = None
    ) -> None:
        super().__init__(obi_home)
        self._rows = rows

    def claims(self, ledger_path: str, tickets: Sequence[str]) -> LabFillClaimFacts:
        facts = super().claims(ledger_path, tickets)
        if isinstance(facts.open_claims, str):
            return facts
        try:
            table = open_claims_of(
                self._rows.open_claims(
                    reader=LAB_FILL_PORTS_READER,
                    window_hours=LAB_FILL_PORTS_WINDOW_HOURS,
                )
            )
        except LedgerReadError as exc:
            return LabFillClaimFacts(
                index=facts.index,
                open_claims=f"open-claims unread: {exc}",
                staleness_hours=facts.staleness_hours,
            )
        return LabFillClaimFacts(
            index=facts.index,
            open_claims=[*facts.open_claims, *table],
            staleness_hours=facts.staleness_hours,
        )


__all__ = ["StateTableOwnerReader", "open_claims_of"]
