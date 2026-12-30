# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The conditional store of the window row and dispatch records (OMN-28609)."""

from __future__ import annotations

from typing import Literal, Protocol


class ProtocolStoredRow(Protocol):
    """One stored payload and its version; version 0 is "no row"."""

    @property
    def payload(self) -> str | None:
        """The stored payload, or None when there is no row."""

    @property
    def version(self) -> int:
        """The version of the stored row, 0 when there is no row."""


class ProtocolPrLandingWindowStore(Protocol):
    """Conditional writes. A false answer ends the attempt; an unreadable store raises."""

    def load(self, key: str) -> ProtocolStoredRow:
        """The payload and version stored at this key."""

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        """Whether the payload was written over the expected version."""

    def claim_open(
        self,
        record_key: str,
        record_payload: str,
        key: str,
        expected_version: int,
        payload: str,
    ) -> Literal["duplicate", "won", "lost"]:
        """Whether the record and the row were written together, or why not."""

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
    ) -> bool:
        """Whether the payload was written while the guard row kept its version."""
