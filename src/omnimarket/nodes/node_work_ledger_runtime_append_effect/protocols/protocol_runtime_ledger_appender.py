# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The appender the ONEX runtime registers in its container for the runtime-hosted append node (OMN-19609)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)


@runtime_checkable
class ProtocolRuntimeLedgerAppender(Protocol):
    """One check-then-append step on the runtime's store, under its lock, judged and answered as a receipt."""

    def handle(
        self, request: ModelWorkLedgerAppendRequest, *, writer_principal: str
    ) -> ModelWorkLedgerAppendReceipt: ...


@runtime_checkable
class ProtocolRuntimeWriterPrincipal(Protocol):
    """The broker login of the runtime, the only writer principal the append accepts."""

    principal: str


__all__: list[str] = ["ProtocolRuntimeLedgerAppender", "ProtocolRuntimeWriterPrincipal"]
