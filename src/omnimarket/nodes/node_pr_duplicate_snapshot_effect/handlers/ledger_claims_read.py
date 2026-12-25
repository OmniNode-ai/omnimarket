# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The duplicate guard's claims read: one open-claims point read, asked once more when it fails, never a skip (OMN-26433, OMN-26387).

The guard's fold keeps a CLAIM live until a later TERMINAL or RELEASE, while its lane has written any row in the last 0.75
hours. The work-ledger query's ``open-claims`` point query answers exactly that set from its state table: each CLAIM opened inside
the window that no later TERMINAL or RELEASE closed, with the newest row of its lane. The guard used to make two ``rows`` reads
(the last hour's rows, then the lanes' CLAIM, TERMINAL and RELEASE rows); ``rows`` is not a point kind, so both waited in the one
shared window-read queue of the answerer, whose consumer lag stood over its ceiling for days and timed the guard out at 121.6
seconds (2026-12-15), while the point query answered 148 claims in 1.9 to 5.2 seconds. The read goes through the ledger reader
node and none opens the ledger file. Each ``OPEN-CLAIM`` line is rendered as the two ledger rows the fold reads, the CLAIM at its
claim stamp and a STATUS row at the lane's newest-row stamp, so the guard's own 0.75 hour quiet rule decides what is live. A read
that fails or times out (``LedgerReadError``) is asked once more, the same read; when the retry fails too, or the declared total
budget is spent, the error reaches the caller, which refuses unchecked. The waits and the budget are the node contract's
(``ModelLedgerClaimsReadConfig``), and the clock is the caller's.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path

import yaml

from omnimarket.models.model_ledger_claims_read import ModelLedgerClaimsReadConfig
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

logger = logging.getLogger(__name__)

__all__ = ["load_ledger_read_config", "read_claims_text"]


@cache
def load_ledger_read_config() -> ModelLedgerClaimsReadConfig:
    """The claims read's reader, windows and waits from the snapshot node's own contract."""
    contract = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    return ModelLedgerClaimsReadConfig.model_validate(contract["config"]["ledger_read"])


def _bounded(
    read: Callable[[ProtocolLedgerRowsReader], tuple[str, ...]],
    reader_for: Callable[[float], ProtocolLedgerRowsReader],
    config: ModelLedgerClaimsReadConfig,
    clock: Callable[[], float],
    started: float,
) -> tuple[str, ...]:
    """One read, and once more when it fails: each wait is its declared one or what is left of the total budget."""
    failures: list[str] = []
    for declared in (config.primary_timeout_s, config.retry_timeout_s):
        left = config.total_budget_s - (clock() - started)
        if left <= 0:
            failures.append(f"the read budget of {config.total_budget_s:g} s is spent")
            break
        try:
            return read(reader_for(min(declared, left)))
        except LedgerReadError as failure:
            logger.warning("claims read failed (%s)", failure)
            failures.append(str(failure))
    raise LedgerReadError("; ".join(failures))


_OPEN_CLAIM = re.compile(
    r"^OPEN-CLAIM lane=(?P<lane>\S+) claim=(?P<claim>\S+) .*?\bnewest-row=(?P<newest>\S+)"
)
_HEADING = "open-claims since="


def _rows_of(line: str) -> tuple[str, ...]:
    """One ``OPEN-CLAIM`` line as the CLAIM row it opened and the STATUS row of its lane's newest row, or no row when it is no such line."""
    head, *tail = line.strip().split(" | ")
    match = _OPEN_CLAIM.match(head)
    if match is None:
        return ()
    lane = match["lane"]
    cells = [f"lane={lane}"]
    for key in ("ticket", "pr", "plan"):
        found = re.search(rf"\b{key}=(\S+)", head)
        if found and found[1] != "none":
            cells.append(f"{key}={found[1]}")
    claim = " | ".join((match["claim"], "CLAIM", *cells, *tail))
    heartbeat = " | ".join(
        (match["newest"], "STATUS", f"lane={lane}", "open-claim newest row")
    )
    return (claim, heartbeat)


def read_claims_text(
    reader_for: Callable[[float], ProtocolLedgerRowsReader],
    config: ModelLedgerClaimsReadConfig | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """The ledger rows the claim fold reads; ``LedgerReadError`` when the read and its retry both fail.

    ``reader_for`` gives a reader that waits at most the seconds it is passed (the declared bound of the read) and ``clock``
    reads seconds, so the total budget is the caller's to measure.
    """
    config = config or load_ledger_read_config()

    def open_claims(reader: ProtocolLedgerRowsReader) -> tuple[str, ...]:
        lines = reader.open_claims(
            reader=config.reader, window_hours=config.window_hours
        )
        if not any(line.startswith(_HEADING) for line in lines):
            # An answer with no heading is not an answer of the query; an unread ledger is never an empty one.
            raise LedgerReadError("the open-claims answer carried no heading line")
        return lines

    lines = _bounded(open_claims, reader_for, config, clock, clock())
    return "\n".join(row for line in lines for row in _rows_of(line))
