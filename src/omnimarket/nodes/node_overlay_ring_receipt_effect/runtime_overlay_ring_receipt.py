# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the ring receipt writer on the ring host, run by the overlay store tick after its refresh (OMN-27316)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.overlay_store.ring_receipts_bus import BusRingReceipts
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import (
    ModelOverlayRingProbeRequest,
    ModelOverlayRingProbeResult,
    ModelOverlayRingReceipt,
    ModelOverlayStoreReadOverlay,
)
from omnimarket.nodes.node_overlay_ring_receipt_effect.handlers import (
    HandlerOverlayRingReceiptWrite,
    LabHostTablePlacementProbe,
    lab_run_from_contract,
    ring_receipt_topic,
)

NODE = "node_overlay_ring_receipt_effect"


class _BusPublisher:
    def __init__(
        self, open_bus: Callable[[], AbstractAsyncContextManager[Any]]
    ) -> None:
        self._open_bus = open_bus

    async def publish(self, topic: str, receipt: ModelOverlayRingReceipt) -> None:
        async with self._open_bus() as bus:
            await bus.publish(
                topic,
                f"{receipt.ring_host}:{receipt.overlay_id}".encode(),
                receipt.model_dump_json().encode("utf-8"),
            )


def build_writer(
    overlay: ModelOverlayStoreReadOverlay,
    env: Mapping[str, str],
    snapshot: FileOverlaySnapshot,
    host: str,
    ring_hosts: Mapping[str, str],
) -> HandlerOverlayRingReceiptWrite:
    bootstrap = overlay.kafka_bootstrap

    def open_bus() -> AbstractAsyncContextManager[Any]:
        return open_lane_bus(
            bus="kafka",
            lane=None if bootstrap else overlay.bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(env),
        )

    log = BusRingReceipts(
        open_bus=open_bus,
        topic=ring_receipt_topic(),
        group_prefix=f"{NODE}.{host}",
        window_s=overlay.read_window_s,
        ring_hosts=ring_hosts,
    )
    return HandlerOverlayRingReceiptWrite(
        host=host,
        snapshot=snapshot,
        ring_hosts=ring_hosts,
        placement_probe=LabHostTablePlacementProbe(),
        lab_run=lab_run_from_contract(env),
        receipt_log=log,
        publisher=_BusPublisher(open_bus),
    )


async def write_ring_receipts(
    overlay: ModelOverlayStoreReadOverlay,
    env: Mapping[str, str],
    snapshot: FileOverlaySnapshot,
    host: str,
    ring_hosts: Mapping[str, str],
) -> list[ModelOverlayRingProbeResult]:
    """One pass over every overlay this host is the ring host of. A failing pass never fails the tick."""
    ringed = [o for o, ring in ring_hosts.items() if ring == host]
    if not ringed:
        return []
    writer = build_writer(overlay, env, snapshot, host, ring_hosts)
    results: list[ModelOverlayRingProbeResult] = []
    for overlay_id in ringed:
        try:
            results.append(
                await writer.handle(ModelOverlayRingProbeRequest(overlay_id=overlay_id))
            )
        except (
            Exception
        ) as exc:  # the broker down leaves no receipt, so the other hosts hold
            sys.stderr.write(
                f"{NODE}: {overlay_id}: no receipt written: {type(exc).__name__}: {exc}\n"
            )
    return results


__all__ = ["build_writer", "write_ring_receipts"]
