# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One run of the daily database snapshot: dump to a second host, restore, compare with the manifest (OMN-27588).

The dump is cut inside the database container and streamed to the store host; the manifest (row count and
newest row of each ledger table) is read from the database snapshot the dump was cut from. A run is
verified only when the dump's digest read on the store host equals the one taken in transit and every
table of a scratch restore matches the manifest. Any other end is a typed outcome that raises the alert.
"""

from __future__ import annotations

from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_snapshot import (
    host_key,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    EnumDailyOutcome,
    ModelDailyRequest,
    ModelDailyResult,
    find_mismatches,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolDailyDumper,
    ProtocolDailyReplicator,
    ProtocolDailyReporter,
    ProtocolDailyRestorer,
    ProtocolDailyStore,
)


class HandlerWorkLedgerDaily:
    def __init__(
        self,
        *,
        source_host: str,
        store_host: str,
        dumper: ProtocolDailyDumper,
        store: ProtocolDailyStore,
        restorer: ProtocolDailyRestorer,
        reporter: ProtocolDailyReporter,
        keep: int,
        min_free_bytes: int,
        replica_host: str | None = None,
        replicator: ProtocolDailyReplicator | None = None,
    ) -> None:
        self._source_host = source_host
        self._store_host = store_host
        self._dumper = dumper
        self._store = store
        self._restorer = restorer
        self._reporter = reporter
        self._keep = keep
        self._min_free = min_free_bytes
        self._replica_host = replica_host
        self._replicator = replicator

    def handle(self, request: ModelDailyRequest) -> ModelDailyResult:
        result = self._run(request.run_id)
        self._reporter.report(result)
        return result

    def _run(self, run_id: str) -> ModelDailyResult:
        if host_key(self._source_host) == host_key(self._store_host):
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.REFUSED_SAME_HOST,
                detail=f"the store is on the database host {self._source_host}",
            )
        if self._replica_host is not None and host_key(self._replica_host) in {
            host_key(self._source_host),
            host_key(self._store_host),
        }:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.REFUSED_SAME_HOST,
                detail=f"the second copy is on {self._replica_host}, a host that already holds the database or the first copy",
            )
        try:
            free = self._store.free_bytes()
        except CopyStepError as exc:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.TRANSFER_MISMATCH,
                detail=f"free space on the store host could not be read: {exc}",
            )
        if free < self._min_free:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.REFUSED_LOW_SPACE,
                detail=f"store has {free} bytes free, the floor is {self._min_free}",
            )
        try:
            manifest = self._dumper.dump(run_id)
        except CopyStepError as exc:
            return ModelDailyResult(
                run_id=run_id, outcome=EnumDailyOutcome.DUMP_FAILED, detail=str(exc)
            )
        try:
            placed = self._store.digest(run_id)
        except CopyStepError as exc:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.TRANSFER_MISMATCH,
                detail=f"the stored dump could not be read back: {exc}",
                manifest=manifest,
            )
        if placed != (manifest.dump_sha256, manifest.dump_bytes):
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.TRANSFER_MISMATCH,
                detail=(
                    f"the dump on the store host is {placed[1]} bytes with digest {placed[0][:12]}, "
                    f"the stream carried {manifest.dump_bytes} bytes with digest {manifest.dump_sha256[:12]}"
                ),
                manifest=manifest,
            )
        try:
            restored = self._restorer.restore(run_id)
        except CopyStepError as exc:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.RESTORE_FAILED,
                detail=str(exc),
                manifest=manifest,
            )
        mismatches = find_mismatches(manifest.tables, restored)
        if mismatches:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.RESTORE_MISMATCH,
                detail=f"{len(mismatches)} differences from the manifest: {mismatches[0]}",
                manifest=manifest,
                restored=restored,
                mismatches=mismatches,
            )
        try:
            self._store.mark_verified(run_id)
        except CopyStepError as exc:
            return ModelDailyResult(
                run_id=run_id,
                outcome=EnumDailyOutcome.TRANSFER_MISMATCH,
                detail=f"the verified marker could not be written: {exc}",
                manifest=manifest,
                restored=restored,
            )
        detail = f"{len(restored)} tables restored on a scratch database and matched the manifest"
        if self._replicator is not None:
            try:
                copied = self._replicator.replicate(run_id)
            except CopyStepError as exc:
                return ModelDailyResult(
                    run_id=run_id,
                    outcome=EnumDailyOutcome.REPLICA_FAILED,
                    detail=f"the second copy could not be made: {exc}",
                    manifest=manifest,
                    restored=restored,
                )
            if copied != (manifest.dump_sha256, manifest.dump_bytes):
                return ModelDailyResult(
                    run_id=run_id,
                    outcome=EnumDailyOutcome.REPLICA_MISMATCH,
                    detail=(
                        f"the second copy reads back {copied[1]} bytes with digest {copied[0][:12]}, "
                        f"the manifest holds {manifest.dump_bytes} bytes with digest {manifest.dump_sha256[:12]}"
                    ),
                    manifest=manifest,
                    restored=restored,
                )
            detail += "; the second copy read back with the same digest"
        try:
            pruned = self._store.prune(self._keep)
        except CopyStepError as exc:
            pruned = ()
            detail += f"; older runs were not pruned: {exc}"
        return ModelDailyResult(
            run_id=run_id,
            outcome=EnumDailyOutcome.VERIFIED,
            detail=detail,
            manifest=manifest,
            restored=restored,
            pruned=pruned,
        )
