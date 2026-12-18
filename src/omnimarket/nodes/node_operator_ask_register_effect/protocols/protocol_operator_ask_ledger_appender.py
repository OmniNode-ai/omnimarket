# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger append port of node_operator_ask_register_effect (OMN-27725)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ModelOperatorAskRegisterRequest,
    ModelOperatorAskRegisterResult,
)


class ProtocolOperatorAskDecider(Protocol):
    """The ask register's decision: one action per row (node_operator_ask_register_compute's handler)."""

    def handle(
        self, request: ModelOperatorAskRegisterRequest
    ) -> ModelOperatorAskRegisterResult: ...


class ProtocolOperatorAskLedgerAppender(Protocol):
    """Send one ledger append request and wait for its receipt (None: no receipt in time)."""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None: ...


__all__ = ["ProtocolOperatorAskDecider", "ProtocolOperatorAskLedgerAppender"]
