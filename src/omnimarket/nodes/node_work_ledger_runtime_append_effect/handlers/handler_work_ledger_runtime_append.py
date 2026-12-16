# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger append the ONEX runtime hosts (OMN-19609).

The serve process of a lab host builds the append handler itself, takes the one-serve lock and opens the database. Here the
runtime builds this handler and gives it the store connection and the lock; it opens nothing and holds no process lock.
The check-then-append step is the append handler's own, run on the database alone: the lookup of the request id, the
judge, the append and the hand-on of the accepted rows all happen under the injected lock, so two replicas judge and
append one at a time. The writer is the runtime's own broker login, injected, never read from the payload.
"""

from __future__ import annotations

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    NoLedgerFile,
    load_append_if_absent_policy,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    ProtocolBusAcceptedSink,
    ProtocolBusLedgerJudge,
    ProtocolBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    ProtocolLedgerAppendLock,
)


class HandlerWorkLedgerRuntimeAppend:
    """Appends one request's rows to the injected store, once per request id, under the injected lock."""

    def __init__(
        self,
        *,
        store: ProtocolBusLedgerStore,
        lock: ProtocolLedgerAppendLock,
        judge: ProtocolBusLedgerJudge,
        writer_principal: str,
        host_name: str,
        accepted: ProtocolBusAcceptedSink | None = None,
    ) -> None:
        self._writer_principal = writer_principal
        self._append = HandlerWorkLedgerAppendEffect(
            None,
            NoLedgerFile(),
            host_name,
            writer_principals=(writer_principal,),
            append_lock=lock,
            append_if_absent=load_append_if_absent_policy(),
            fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
            bus_store=store,
            bus_judge=judge,
            bus_accepted=accepted,
        )

    def handle(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt:
        return self._append.handle(request, writer_principal=self._writer_principal)


__all__: list[str] = ["HandlerWorkLedgerRuntimeAppend"]
