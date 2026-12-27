# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the escalation report writes: the ledger MSG and the landing state, with the clock and the recipient."""

from __future__ import annotations

from typing import Any, Protocol


class ProtocolHostileReportPort(Protocol):
    def ledger_append(self, row: str) -> tuple[bool, str]: ...

    def stamp(self) -> str: ...

    def orchestrator_lane(self) -> str: ...

    def sidecar_merge(self, update: dict[str, Any]) -> None: ...
