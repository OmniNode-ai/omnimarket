# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep the receipt a local Done gate run published, for the hosted verifier (OMN-26725).

A local_done_gate run's verdict carries its receipt on the node's terminal
topic. This node subscribes to that topic and its handler appends the receipt,
when there is one, to the store a hosted run reads. A verdict without a receipt (a hosted
run, or a run that resolved no contract revision) stores nothing.
"""

from __future__ import annotations

import logging

from omnimarket.config.state_root import (
    ONEX_STATE_ROOT_ENV_KEYS,
    OnexStateRootUnconfiguredError,
)
from omnimarket.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.models.model_dod_verify_state import ModelDodVerifyState
from omnimarket.models.model_local_done_gate_receipt import ModelLocalDoneGateReceipt
from omnimarket.models.model_local_done_gate_receipt_store import (
    FilesystemLocalDoneGateReceiptStore,
    default_receipt_store,
)
from omnimarket.models.model_local_done_gate_receipt_stored import (
    ModelLocalDoneGateReceiptStored,
)

logger = logging.getLogger(__name__)


class HandlerLocalDoneGateReceiptStore:
    """Persist a local Done gate receipt read off the terminal topic."""

    def __init__(
        self, *, store: FilesystemLocalDoneGateReceiptStore | None = None
    ) -> None:
        self._store = store

    def handle(
        self, verdict: ModelDodVerifyCompletedEvent | ModelDodVerifyState
    ) -> ModelLocalDoneGateReceiptStored:
        """Store the verdict's receipt, if any, and report whether it was stored."""
        # OMN-26725: a multi-contract run carries one receipt per contract.
        stored = [
            self.store_receipt(receipt)
            for receipt in (
                verdict.local_done_gate_receipt,
                *verdict.local_done_gate_receipts,
            )
        ]
        return ModelLocalDoneGateReceiptStored(
            ticket_id=verdict.ticket_id, stored=any(stored)
        )

    def store_receipt(self, receipt: ModelLocalDoneGateReceipt | None) -> bool:
        """Return True when the receipt was stored.

        A receipt that arrives with no state root to keep it in raises: answering
        ``stored=False`` read the same as a verdict that carried no receipt, so the
        hosted gate saw no receipt and nothing named why (OMN-26725).
        """
        if receipt is None:
            return False
        store = self._store if self._store is not None else default_receipt_store()
        if store is None:
            raise OnexStateRootUnconfiguredError(
                "keeping a local Done gate receipt "
                f"(none of {', '.join(ONEX_STATE_ROOT_ENV_KEYS)} is set)"
            )
        store.append(receipt)
        logger.info(
            "local Done gate receipt stored: ticket=%s contract_sha=%s items=%d host=%s run=%s path=%s",
            receipt.ticket_id,
            receipt.contract_sha,
            len(receipt.items),
            receipt.host,
            receipt.run_id,
            store.path_for(receipt.ticket_id),
        )
        return True


__all__: list[str] = ["HandlerLocalDoneGateReceiptStore"]
