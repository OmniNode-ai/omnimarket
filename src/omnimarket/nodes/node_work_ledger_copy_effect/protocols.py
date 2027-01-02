# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four seams of the second copy: the source, the target store, the restore drill, the report."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import IO, Protocol

from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    ModelCopyResult,
    ModelDrillResult,
    ModelFileFacts,
    ModelLedgerRow,
    ModelRowFacts,
    ModelSnapshotBundle,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    ModelOffsiteObject,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_daily import (
    ModelDailyManifest,
    ModelDailyResult,
    ModelFreshnessResult,
    ModelTableFacts,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    ModelStoreManifest,
    ModelStoreSnapshotResult,
    ModelStoreTableCount,
)


class CopyStepError(Exception):
    """A seam could not do its step. ``step`` is ``dump``, ``transfer`` or ``drill``."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step


class ProtocolStoreDumps(Protocol):
    def declared_stores(self) -> tuple[str, ...]:
        """The stores this run must copy."""

    """The settings store and key store seams. Every failure is a ``CopyStepError`` that carries no store value."""

    def holder_node(self, store: str) -> str: ...

    def target_host(self) -> str: ...

    def target_destination(self) -> str:
        """The second host as the setting spells it."""

    def target_addresses(self) -> tuple[str, ...]:
        """The addresses the second host holds; ``CopyStepError`` if unreadable."""

    def cluster_copy_hosts(self) -> tuple[str, ...]:
        """The machines the setting says hold a copy of the cluster database; empty when it names none."""

    def free_bytes(self) -> int: ...

    def dump(self, store: str, run_id: str) -> ModelStoreManifest: ...

    def digest(self, store: str, run_id: str) -> tuple[str, int]: ...

    def restore(self, store: str, run_id: str) -> tuple[ModelStoreTableCount, ...]: ...

    def mark_verified(self, manifest: ModelStoreManifest) -> None: ...

    def prune(self, store: str) -> int: ...


class ProtocolStoreSnapshotReporter(Protocol):
    def report_stores(self, result: ModelStoreSnapshotResult) -> None: ...


class ProtocolCopySource(Protocol):
    def cutoff(self) -> datetime:
        """The database's own clock now; rows projected at or before it are the copy's rows."""

    def row_facts(self, cutoff: datetime) -> ModelRowFacts: ...

    def dump(self, workdir: Path) -> Path:
        """Write the projection tables to one dump file under ``workdir``."""

    def snapshot_file(self, workdir: Path) -> tuple[Path, ModelFileFacts]:
        """Copy the live ledger file's current bytes under ``workdir``; return the copy and its facts."""

    def archive_dir(self) -> Path: ...


class ProtocolCopyStore(Protocol):
    def free_bytes(self) -> int: ...

    def put(self, run_id: str, files: Sequence[Path], archive_dir: Path) -> int:
        """Place the files and the archive rolls on the target; return the bytes written."""

    def digests(self, run_id: str) -> dict[str, str]:
        """The sha256 of each placed file, read on the target, keyed by file name."""

    def prune(self, keep: int) -> tuple[str, ...]: ...


class ProtocolCopyDrill(Protocol):
    def restore(
        self, run_id: str, cutoff: datetime
    ) -> tuple[ModelRowFacts, ModelFileFacts]:
        """Restore the placed copy into a throwaway database; read back its rows and file."""


class ProtocolCopyReporter(Protocol):
    def report(self, result: ModelCopyResult) -> None: ...


class ProtocolLedgerRowSource(Protocol):
    """Rows of the accepted-row topic or of the projection, in sequence order."""

    def rows(self) -> tuple[ModelLedgerRow, ...]: ...


class ProtocolSnapshotStore(Protocol):
    """Lab storage the snapshots are written to and read from."""

    def write(self, bundle: ModelSnapshotBundle) -> None: ...

    def read(self, run_id: str) -> ModelSnapshotBundle | None:
        """The snapshot as it lies on storage; no verification is done here."""

    def newest(self) -> str | None: ...

    def prune(self, keep: int) -> tuple[str, ...]: ...


class ProtocolSourceProbe(Protocol):
    def reachable(self, host: str, port: int) -> bool:
        """Whether this host can open a connection to ``host:port``; raises ``CopyStepError`` if unknowable."""


class ProtocolTableRebuilder(Protocol):
    def rebuild(
        self, topic_rows: Sequence[ModelLedgerRow]
    ) -> tuple[ModelLedgerRow, ...]:
        """Build an empty scratch table from the topic rows alone; return what it then holds."""


class ProtocolDrillReporter(Protocol):
    def report(self, result: ModelDrillResult) -> None: ...


class ProtocolDailyDumper(Protocol):
    def dump(self, run_id: str) -> ModelDailyManifest:
        """Cut the ledger tables from the database in one snapshot, read the manifest from that same
        snapshot and stream the dump to the store host. Raises ``CopyStepError`` on any failure."""


class ProtocolDailyStore(Protocol):
    def free_bytes(self) -> int: ...

    def digest(self, run_id: str) -> tuple[str, int]:
        """The sha256 and byte size of the dump as it lies on the store host."""

    def prune(self, keep: int) -> tuple[str, ...]: ...

    def mark_verified(self, run_id: str) -> None:
        """Leave the marker that names this run a copy that restored and matched its manifest."""


class ProtocolDailyRestorer(Protocol):
    def restore(self, run_id: str) -> tuple[ModelTableFacts, ...]:
        """Restore the stored dump into a scratch database; read each table's count and newest row."""


class ProtocolDailyReporter(Protocol):
    def report(self, result: ModelDailyResult) -> None: ...


class ProtocolDailyReplicator(Protocol):
    def replicate(self, run_id: str) -> tuple[str, int]:
        """Copy the stored run to the second host and return the sha256 and byte size read back there."""


class ProtocolDailyVerifiedStore(Protocol):
    def newest_verified(self) -> str | None:
        """The run id of the newest copy that was restored and matched its manifest, or None."""

    def why_none_verified(self) -> str:
        """The step that left the store without a verified copy; ``CopyStepError`` if unreadable."""


class ProtocolStoreVerifiedMarkers(Protocol):
    def declared_stores(self) -> tuple[str, ...]:
        """The stores a verified copy is required of."""

    def newest_verified(self, store: str) -> str | None:
        """The run id of the newest verified copy of one store, or None; ``CopyStepError`` if unreadable."""


class ProtocolDailyFreshnessReporter(Protocol):
    def report_freshness(self, result: ModelFreshnessResult) -> None: ...


class ProtocolByteSink(Protocol):
    def write(self, data: bytes, /) -> int:
        """Take the next bytes."""

    def flush(self) -> None: ...


class ProtocolStreamCipher(Protocol):
    def encrypt(self, source: IO[bytes], sink: ProtocolByteSink) -> None:
        """Write the encrypted form of ``source`` to ``sink``."""

    def decrypt(self, source: IO[bytes], sink: IO[bytes]) -> None:
        """Write the plain form of ``source`` to ``sink``."""


class ProtocolOffsiteStore(Protocol):
    def put(
        self, name: str, produce: Callable[[ProtocolByteSink], object]
    ) -> ModelOffsiteObject:
        """Create one new object from what ``produce`` writes; ``CopyStepError`` if it was not created."""
