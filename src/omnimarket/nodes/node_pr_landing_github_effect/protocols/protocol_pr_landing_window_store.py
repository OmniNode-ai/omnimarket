# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The conditional store of the window row and dispatch records (OMN-28609)."""

from __future__ import annotations

from typing import Literal, Protocol


class ProtocolStoredRow(Protocol):
    """One stored payload and its version; version 0 is "no row"."""

    @property
    def payload(self) -> str | None: ...
    @property
    def version(self) -> int: ...


class ProtocolPrLandingWindowStore(Protocol):
    """Conditional writes. A false answer ends the attempt; an unreadable store raises."""

    def load(self, key: str) -> ProtocolStoredRow: ...

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool: ...

    def claim_open(
        self,
        record_key: str,
        record_payload: str,
        key: str,
        expected_version: int,
        payload: str,
    ) -> Literal["duplicate", "won", "lost"]: ...

    def compare_and_set_guarded(
        self,
        key: str,
        expected_version: int,
        payload: str,
        *,
        guard_table: str,
        guard_key_column: str,
        guard_key: str,
        guard_version: int,
    ) -> bool: ...
