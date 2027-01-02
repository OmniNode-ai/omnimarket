# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binds the copy handler to its real seams from the overlay."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
    DsnDumper,
    ReplicaHost,
    ScratchRestorer,
    StoreHost,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_real import (
    AppendReporter,
    DockerDrill,
    PostgresSource,
    Runner,
    SshStore,
    run_command,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_snapshot import (
    AppendDrillReporter,
    CommandRowSource,
    CommandSourceProbe,
    DirectorySnapshotStore,
    SqliteTableRebuilder,
    machine_host_name,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_store_snapshot import (
    KubeStoreDumps,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_database_offsite_copy import (
    HandlerDatabaseOffsiteCopy,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_copy import (
    HandlerWorkLedgerCopy,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily import (
    HandlerWorkLedgerDaily,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily_freshness import (
    HandlerWorkLedgerDailyFreshness,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_snapshot import (
    HandlerWorkLedgerRestoreDrill,
    HandlerWorkLedgerSnapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_store_snapshot import (
    HandlerWorkLedgerStoreSnapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    ModelCopyOverlay,
    ModelDailyOverlay,
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    ProtocolOffsiteStore,
    ProtocolStreamCipher,
)


def create_handler_database_offsite_copy(
    store: ProtocolOffsiteStore, cipher: ProtocolStreamCipher
) -> HandlerDatabaseOffsiteCopy:
    return HandlerDatabaseOffsiteCopy(store=store, cipher=cipher)


def create_handler_work_ledger_copy(
    overlay: ModelCopyOverlay, environ: Mapping[str, str]
) -> HandlerWorkLedgerCopy:
    return HandlerWorkLedgerCopy(
        source=PostgresSource(overlay, environ),
        store=SshStore(overlay),
        drill=DockerDrill(overlay),
        reporter=AppendReporter(overlay, environ=dict(environ)),
        keep=overlay.target.keep,
        min_free_bytes=overlay.target.min_free_bytes,
    )


def create_handler_work_ledger_snapshot(
    overlay: ModelSnapshotOverlay,
    environ: Mapping[str, str],
    run: Runner = run_command,
    local_host: str | None = None,
) -> HandlerWorkLedgerSnapshot:
    return HandlerWorkLedgerSnapshot(
        source_host=overlay.source.host,
        store_host=overlay.store.host,
        local_host=local_host or machine_host_name(),
        topic=CommandRowSource(
            overlay.source.topic_export_argv,
            overlay.source.export_timeout_seconds,
            run=run,
            environ=dict(environ),
        ),
        projection=CommandRowSource(
            overlay.source.projection_export_argv,
            overlay.source.export_timeout_seconds,
            run=run,
            environ=dict(environ),
        ),
        store=DirectorySnapshotStore(overlay.store.directory),
        keep=overlay.store.keep,
    )


def create_handler_work_ledger_restore_drill(
    overlay: ModelSnapshotOverlay,
    environ: Mapping[str, str],
    run: Runner = run_command,
    local_host: str | None = None,
) -> HandlerWorkLedgerRestoreDrill:
    return HandlerWorkLedgerRestoreDrill(
        drill_host=overlay.drill.host,
        local_host=local_host or machine_host_name(),
        source_host=overlay.source.host,
        source_port=overlay.source.port,
        store=DirectorySnapshotStore(overlay.store.directory),
        probe=CommandSourceProbe(
            overlay.drill.reachability_argv,
            overlay.drill.probe_timeout_seconds,
            run=run,
        ),
        rebuilder=SqliteTableRebuilder(overlay.drill.scratch_table),
        reporter=AppendDrillReporter(
            overlay,
            overlay.drill.probe_timeout_seconds,
            run=run,
            environ=dict(environ),
        ),
    )


def create_handler_work_ledger_daily(
    overlay: ModelDailyOverlay,
    login: str,
) -> HandlerWorkLedgerDaily:
    return HandlerWorkLedgerDaily(
        source_host=overlay.source.host,
        store_host=overlay.store.ssh_target,
        dumper=DsnDumper(overlay, login),
        store=StoreHost(overlay),
        restorer=ScratchRestorer(overlay),
        reporter=DailyReporter(overlay),
        keep=overlay.store.keep,
        min_free_bytes=overlay.store.min_free_bytes,
        replica_host=overlay.replica.ssh_target,
        replicator=ReplicaHost(overlay),
    )


def create_handler_work_ledger_store_snapshot(
    overlay: ModelDailyOverlay,
) -> HandlerWorkLedgerStoreSnapshot:
    stores = overlay.stores
    lanes = None if stores is None else stores.lane_databases
    return HandlerWorkLedgerStoreSnapshot(
        dumps=None if stores is None else KubeStoreDumps(stores),
        reporter=DailyReporter(overlay),
        min_free_bytes=0 if stores is None else stores.min_free_bytes,
        lanes=None
        if stores is None or lanes is None
        else KubeStoreDumps(stores, lanes=lanes),
        lane_min_free_bytes=0 if lanes is None else lanes.min_free_bytes,
    )


def create_handler_work_ledger_daily_freshness(
    overlay: ModelDailyOverlay,
) -> HandlerWorkLedgerDailyFreshness:
    stores = overlay.stores
    lanes = None if stores is None else stores.lane_databases
    return HandlerWorkLedgerDailyFreshness(
        store=StoreHost(overlay),
        stores=None if overlay.stores is None else KubeStoreDumps(overlay.stores),
        reporter=DailyReporter(overlay),
        max_age=timedelta(hours=overlay.freshness_max_age_hours),
        lanes=None
        if stores is None or lanes is None
        else KubeStoreDumps(stores, lanes=lanes),
        lane_max_age=None if lanes is None else timedelta(hours=lanes.age_bound_hours),
    )


__all__ = [
    "create_handler_database_offsite_copy",
    "create_handler_work_ledger_copy",
    "create_handler_work_ledger_daily",
    "create_handler_work_ledger_daily_freshness",
    "create_handler_work_ledger_restore_drill",
    "create_handler_work_ledger_snapshot",
    "create_handler_work_ledger_store_snapshot",
]
