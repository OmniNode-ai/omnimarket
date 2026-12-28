# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The conditional store of the window row, its grants and dispatch records (OMN-28609)."""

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

    def load_prefix(self, prefix: str) -> tuple[str, ...]: ...

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool: ...

    def first_act(
        self,
        record_key: str,
        won_payload: str,
        lost_payload: str,
        key: str,
        expected_version: int,
        payload: str | None,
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
