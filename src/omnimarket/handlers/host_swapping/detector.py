# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Detect the host-swapping exception class from its recorded evidence (OMN-19998).

Pure readers over an exception-queue row: the class is recognised from the words the host pool alarm writes
("answers the probe but is paging"), not only from the label, and the swap-in the probe read is taken from the
``si=<n>KB/s`` cell of the evidence.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

CLASS = "host-swapping"
_PAGING = "answers the probe but is paging"
_SWAP_IN = re.compile(r"\bsi=(?P<kb>\d+(?:\.\d+)?)KB/s")


def classify_block(row: Mapping[str, object]) -> str | None:
    """``host-swapping`` for a row of that class or one whose evidence says the host is paging; else None."""
    if row.get("cls") == CLASS:
        return CLASS
    if _PAGING in str(row.get("evidence", "")):
        return CLASS
    return None


def read_swap_in(evidence: str) -> float | None:
    """The swap-in in KB/s the evidence names, or None when it names none (a memory-PSI-only case)."""
    match = _SWAP_IN.search(evidence)
    return float(match["kb"]) if match else None
