# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One daily run over the settings store, both key stores (OMN-27588 AC4) and, when declared, the workflow
server's database file (OMN-18944).

Each store is dumped to a lab host other than the one that runs it, read back by digest, restored into a scratch
database and compared table by table on row counts. With a recipient certificate declared, the copy is encrypted
in the stream and the restore is made from that same stream, never from the stored file (AC11). Every store ends in a typed outcome and one store's failure
does not stop the others. Any outcome but verified raises the alert, an unread store included.
"""

from __future__ import annotations

from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_daily import (
    ModelDailyRequest,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_snapshot import (
    host_key,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    LAB_STORES,
    EnumStoreOutcome,
    ModelStoreResult,
    ModelStoreSnapshotResult,
    find_count_mismatches,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolStoreDumps,
    ProtocolStoreSnapshotReporter,
)

#: The steps of a dump that are not the dump itself: an encrypted copy is restored while it is dumped.
_DUMP_STEP_OUTCOMES: dict[str, EnumStoreOutcome] = {
    "recipient": EnumStoreOutcome.RECIPIENT_UNREADABLE,
    "stream": EnumStoreOutcome.TRANSFER_MISMATCH,
    "restore-start": EnumStoreOutcome.RESTORE_FAILED,
    "restore-wait": EnumStoreOutcome.RESTORE_FAILED,
    "restore-create": EnumStoreOutcome.RESTORE_FAILED,
    "restore": EnumStoreOutcome.RESTORE_FAILED,
    "restore-count": EnumStoreOutcome.RESTORE_FAILED,
}


class HandlerWorkLedgerStoreSnapshot:
    def __init__(
        self,
        *,
        dumps: ProtocolStoreDumps | None,
        reporter: ProtocolStoreSnapshotReporter,
        min_free_bytes: int = 0,
    ) -> None:
        self._dumps = dumps
        self._reporter = reporter
        self._min_free = min_free_bytes

    def handle(self, request: ModelDailyRequest) -> ModelStoreSnapshotResult:
        names = LAB_STORES if self._dumps is None else self._dumps.declared_stores()
        result = ModelStoreSnapshotResult(
            run_id=request.run_id,
            stores=tuple(self._one(store, request.run_id) for store in names),
        )
        self._reporter.report_stores(result)
        return result

    def _one(self, store: str, run_id: str) -> ModelStoreResult:
        def end(
            outcome: EnumStoreOutcome, detail: str, tables: int = 0, rows: int = 0
        ) -> ModelStoreResult:
            return ModelStoreResult(
                store=store, outcome=outcome, detail=detail, tables=tables, rows=rows
            )

        dumps = self._dumps
        if dumps is None:
            return end(
                EnumStoreOutcome.NOT_DECLARED,
                "the overlay declares no stores, so none is copied",
            )
        try:
            holder = dumps.holder_node(store)
            target = dumps.target_host()
            if host_key(holder) == host_key(target):
                return end(
                    EnumStoreOutcome.REFUSED_SHARED_NODE,
                    f"the second host {target} is the node that runs the store",
                )
            free = dumps.free_bytes()
        except CopyStepError as exc:
            return end(EnumStoreOutcome.UNREAD, str(exc))
        if free < self._min_free:
            return end(
                EnumStoreOutcome.REFUSED_LOW_SPACE,
                f"second host has {free} bytes free, the floor is {self._min_free}",
            )
        try:
            manifest = dumps.dump(store, run_id)
        except CopyStepError as exc:
            outcome = _DUMP_STEP_OUTCOMES.get(exc.step, EnumStoreOutcome.DUMP_FAILED)
            return end(outcome, str(exc))
        tables = len(manifest.tables)
        rows = sum(t.row_count for t in manifest.tables)
        try:
            placed = dumps.digest(store, run_id)
        except CopyStepError as exc:
            return end(EnumStoreOutcome.TRANSFER_MISMATCH, str(exc), tables, rows)
        if placed != (manifest.dump_sha256, manifest.dump_bytes):
            return end(
                EnumStoreOutcome.TRANSFER_MISMATCH,
                "the dump on the second host differs from the stream by digest or size",
                tables,
                rows,
            )
        try:
            restored = dumps.restore(store, run_id)
        except CopyStepError as exc:
            return end(EnumStoreOutcome.RESTORE_FAILED, str(exc), tables, rows)
        mismatches = find_count_mismatches(manifest.tables, restored)
        if mismatches:
            return end(
                EnumStoreOutcome.RESTORE_MISMATCH,
                f"{len(mismatches)} differences from the manifest: {mismatches[0]}",
                tables,
                rows,
            )
        try:
            dumps.mark_verified(manifest)
        except CopyStepError as exc:
            return end(EnumStoreOutcome.TRANSFER_MISMATCH, str(exc), tables, rows)
        detail = "restored into a scratch database and matched the manifest"
        encrypted = manifest.recipient_sha256 is not None
        if encrypted:
            detail += "; the stored copy is encrypted to the declared recipient"
        else:
            detail += "; the stored copy is not encrypted: no recipient certificate is declared"
        try:
            dumps.prune(store)
        except CopyStepError as exc:
            detail += f"; older runs were not pruned: {exc}"
        verified = end(EnumStoreOutcome.VERIFIED, detail, tables, rows)
        return verified.model_copy(update={"encrypted": encrypted})
