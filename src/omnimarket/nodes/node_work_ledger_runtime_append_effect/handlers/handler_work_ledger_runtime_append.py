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
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.append_host_support import (
    error_receipt,
)
from omnimarket.work_ledger_bus.bus import (
    ModelWorkLedgerAppendCommandFailure,
    ProtocolLedgerAppendHandler,
)


class ModelWorkLedgerRuntimeAppendReceipt(ModelWorkLedgerAppendReceipt):
    """The receipt this node returns; the runtime publishes it on the completed topic."""


class ModelWorkLedgerRuntimeAppendFailure(ModelWorkLedgerAppendCommandFailure):
    """The answer to a crash in the append; the runtime publishes it on the failed topic."""


class HandlerWorkLedgerRuntimeAppend:
    """Appends one request's rows through the injected append handler, once per request id.

    The runtime gives this handler the append handler it built on the store connection and the lock, and the writer
    principal of its own broker login. Auto-wiring builds this handler with no arguments, so both default to unset; an
    append that arrives before both are given is answered with an error receipt and lands nothing.
    """

    def __init__(
        self,
        *,
        append: ProtocolLedgerAppendHandler | None = None,
        writer_principal: str | None = None,
    ) -> None:
        self._append = append
        self._writer_principal = writer_principal
        self._host_name = (
            append.host_name if append is not None else "runtime-unconfigured"
        )

    def handle(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerRuntimeAppendReceipt | ModelWorkLedgerRuntimeAppendFailure:
        if self._append is None or self._writer_principal is None:
            receipt = error_receipt(
                request,
                "the runtime has not injected the append handler and the writer principal",
                self._host_name,
            )
        else:
            try:
                receipt = self._append.handle(
                    request, writer_principal=self._writer_principal
                )
            except Exception as error:
                return ModelWorkLedgerRuntimeAppendFailure(
                    request_id=str(request.request_id),
                    ledger_host=self._host_name,
                    error_message=f"{type(error).__name__}: {error}"[-2000:],
                )
        return ModelWorkLedgerRuntimeAppendReceipt(**receipt.model_dump())


__all__: list[str] = [
    "HandlerWorkLedgerRuntimeAppend",
    "ModelWorkLedgerRuntimeAppendFailure",
    "ModelWorkLedgerRuntimeAppendReceipt",
]
