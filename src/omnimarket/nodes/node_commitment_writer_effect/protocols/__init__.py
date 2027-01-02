# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_commitment_writer_effect."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.commitment import (
    ModelCommitmentLedgerRequest,
    ModelCommitmentLedgerResult,
)


class ProtocolCommitmentRowBuilder(Protocol):
    """The commitment ledger, as far as the append handler uses it."""

    def handle(
        self, request: ModelCommitmentLedgerRequest
    ) -> ModelCommitmentLedgerResult: ...


__all__ = ["ProtocolCommitmentRowBuilder"]
