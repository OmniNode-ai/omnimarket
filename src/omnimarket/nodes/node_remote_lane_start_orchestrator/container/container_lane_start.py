# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The binding site of the lane leader: the real adapters and the in-process nodes, from the ``remote_lane_start`` overlay."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from omnibase_spi.protocols.lane import (
    ProtocolLaneHostPool,
    ProtocolLaneHostTransport,
    ProtocolWorkLedgerStore,
)

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)
from omnimarket.nodes.node_remote_lane_effect.handlers.handler_remote_lane_ref import (
    HandlerRemoteLaneRef,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_ledger_file_store import (
    LedgerFileStore,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_pool_snapshot_file import (
    PoolSnapshotFile,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_ssh_transport import (
    SshLaneHostTransport,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_system_clock import (
    SystemClock,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    ModelRemoteLaneStartEffectOverlay,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    OVERLAY_ID,
    ModelRemoteLaneStartOverlay,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.leader import (
    LaneStartLeader,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)


def compose_leader(
    *,
    pool: ProtocolLaneHostPool,
    transport: ProtocolLaneHostTransport,
    store: ProtocolWorkLedgerStore,
    clock: ProtocolClock,
    environ: Mapping[str, str] | None = None,
) -> LaneStartLeader:
    """The leader over the given seams; the overlay and the ledger append effect come from the overlay.

    A key no overlay supplies refuses naming it (``NodeOverlayError``).
    """
    overlay = load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartOverlay, environ)
    start_overlay = load_structured_overlay(
        OVERLAY_ID, ModelRemoteLaneStartEffectOverlay, environ
    )
    ledger = Path(overlay.ledger_path)
    return LaneStartLeader(
        pool=pool,
        transport=transport,
        store=store,
        clock=clock,
        overlay=overlay,
        start_overlay=start_overlay,
        placement=HandlerRemoteLanePlacement(),
        close=HandlerRemoteLaneResult(),
        ref=HandlerRemoteLaneRef(),
        append=HandlerWorkLedgerAppendEffect(
            LocalLedgerAppendCommand(list(overlay.ledger_command)),
            LocalLedgerFile(ledger),
            writer_principals=[overlay.writer_principal],
        ),
    )


def build_leader(environ: Mapping[str, str] | None = None) -> LaneStartLeader:
    """The leader over ssh transport, ledger files, the pool snapshot file and the system clock."""
    overlay = load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartOverlay, environ)
    start_overlay = load_structured_overlay(
        OVERLAY_ID, ModelRemoteLaneStartEffectOverlay, environ
    )
    return compose_leader(
        pool=PoolSnapshotFile(Path(overlay.pool_snapshot_path)),
        transport=SshLaneHostTransport(
            start_overlay.ssh_argv,
            start_overlay.run_dir,
            local_argv=start_overlay.local_argv,
            detach_argv=start_overlay.detach_argv,
        ),
        store=LedgerFileStore(Path(overlay.ledger_path), Path(overlay.outbox_dir)),
        clock=SystemClock(),
        environ=environ,
    )
