# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One daily run over the settings store, both key stores (OMN-27588 AC4) and, when declared, the workflow
server's database file (OMN-18944).

Each store is dumped to a lab host other than the one that runs it and that holds no copy of the cluster database, read back by digest, restored into a scratch
database and compared table by table on row counts. Every store ends in a typed outcome and one store's failure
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

    @staticmethod
    def _cluster_copy_refusal(dumps: ProtocolStoreDumps, target: str) -> str:
        """Why no store copy may go to the second host; empty when it may.

        The host is compared by the name it reports and by the destination the setting gives, so a machine declared by
        either is found.
        """
        holders = {host_key(name) for name in dumps.cluster_copy_hosts()}
        if not holders:
            return "the setting names no machine that holds a cluster database copy, so no second host can be judged"
        destination = dumps.target_destination().rpartition("@")[2]
        if holders & {host_key(target), host_key(destination)}:
            return f"the second host {target} holds a copy of the cluster database"
        return ""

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
            refusal = self._cluster_copy_refusal(dumps, target)
            if refusal:
                return end(EnumStoreOutcome.REFUSED_CLUSTER_COPY, refusal)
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
            return end(EnumStoreOutcome.DUMP_FAILED, str(exc))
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
        try:
            dumps.prune(store)
        except CopyStepError as exc:
            detail += f"; older runs were not pruned: {exc}"
        return end(EnumStoreOutcome.VERIFIED, detail, tables, rows)
