# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The claim port of a pool host (OMN-28560)."""

from __future__ import annotations

from typing import Protocol

from ..models.model_unit_claim import ModelUnitClaim, ModelUnitClaimVerdict, UnitOutcome


class ProtocolUnitClaims(Protocol):
    def claim(
        self, work_unit_id: str, digest: str, command_id: str
    ) -> ModelUnitClaimVerdict: ...

    def finish(
        self, work_unit_id: str, outcome: UnitOutcome, result: dict[str, object]
    ) -> None: ...

    def holds_command(self, command_id: str) -> bool: ...

    def mark_abandoned(self) -> list[ModelUnitClaim]: ...

    def purge(self, older_than_seconds: int) -> int: ...


__all__: list[str] = ["ProtocolUnitClaims"]
