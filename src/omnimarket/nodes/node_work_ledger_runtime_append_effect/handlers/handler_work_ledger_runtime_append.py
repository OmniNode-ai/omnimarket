# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger append the ONEX runtime hosts (OMN-19609).

The serve process of a lab host builds the append handler itself, takes the one-serve lock and opens the database. Here the
runtime builds the append (its store connection, its database advisory lock and the judge) and registers it in its
container; this handler opens nothing and holds no process lock. It resolves the appender and the runtime's own broker
principal at the effect boundary, inside ``handle``, so a wiring gap fails loud when a request arrives. The check-then-append
step runs on the database alone, under the lock, so two replicas judge and append one at a time. The writer is the
runtime's own broker login, never read from the payload.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_work_ledger_runtime_append_effect.models.model_work_ledger_runtime_append_result import (
    ModelWorkLedgerAppendReceipt as ModelRuntimeAppendReceipt,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.protocols.protocol_runtime_ledger_appender import (
    ProtocolRuntimeLedgerAppender,
    ProtocolRuntimeWriterPrincipal,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
APPENDER_PROTOCOL: type[Any] = ProtocolRuntimeLedgerAppender
WRITER_PROTOCOL: type[Any] = ProtocolRuntimeWriterPrincipal


class HandlerWorkLedgerRuntimeAppend:
    """Appends one request's rows through the runtime's appender, once per request id."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelRuntimeAppendReceipt:
        appender: ProtocolRuntimeLedgerAppender = self._container.get_service(
            APPENDER_PROTOCOL
        )
        writer: ProtocolRuntimeWriterPrincipal = self._container.get_service(
            WRITER_PROTOCOL
        )
        receipt = appender.handle(request, writer_principal=writer.principal)
        return ModelRuntimeAppendReceipt.model_validate(receipt.model_dump())


__all__: list[str] = ["HandlerWorkLedgerRuntimeAppend"]
