# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a command binds in its container to read a long ledger window in parts (OMN-26609)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import JsonValue


class ProtocolLedgerQueryClient(Protocol):
    """A command's client of the query node: one request, its whole answer; an error raises."""

    async def query(
        self, request: dict[str, JsonValue], *, timeout_s: float
    ) -> dict[str, JsonValue]: ...


@dataclass(frozen=True)
class ModelQueryPartsBindings:
    """The command's client and clock, and the values of the contract's ``query_parts``."""

    client: ProtocolLedgerQueryClient
    clock: Callable[[], datetime]
    page_size: int
    max_pages: int
    read_timeout_seconds: float
