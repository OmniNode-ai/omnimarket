# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ledger row helpers of the Mac-step surface (moved from the removed lab-fill effect node, OMN-24579)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*=")


def iso_utc(epoch_s: float) -> str:
    """``2026-10-09T01:02:03Z`` for an epoch second."""
    return datetime.fromtimestamp(int(epoch_s), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def request_id(kind: str, run_key: str, attempt: int = 1) -> UUID:
    """The same fire's same row always has the same id."""
    return uuid5(NAMESPACE_URL, f"onex:lab-fill:{kind}:{run_key}:{attempt}")


def stamp_row(row: str, req: UUID, host: str) -> str:
    """``req=`` and ``via=bus:`` before the row's free text, or at its end when it has none."""
    parts = row.split(" | ")
    cells = [f"req={req}", f"via=bus:{host}"]
    if len(parts) > 2 and not FIELD.match(parts[-1].strip()):
        return " | ".join([*parts[:-1], *cells, parts[-1]])
    return " | ".join([*parts, *cells])
