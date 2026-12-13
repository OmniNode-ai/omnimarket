# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A projection runner whose runtime deliveries commit before the aggregate views are read (OMN-23369).

The runtime delivery host keeps one runner and its event loop for the process
(``KeptPools``), and calls ``project_runtime_event`` once per message. That path
never goes through ``run()``, which is where the OMN-22874 coalescer was
enabled, so every delegation write re-read the four whole-table aggregate views
before its offset commit: 4 to 33 s per ``delegate-skill-completed`` message on
the dev lane. This base class enables the coalescer on the first delivery. The
republish then runs once per contract window, off the commit path, and is drained
when the runtime closes the writer.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_projection_delegation.handlers.delegation_aggregate_coalescer import (
    AggregateCoalescer,
)
from omnimarket.projection.envelope import DATA_SOURCE_EXPERIMENT, DATA_SOURCE_REAL
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta


class CoalescingProjectionBase(BaseProjectionRunner):
    """Base runner that coalesces its aggregate republish in the consume loop and per delivery."""

    _coalescer: AggregateCoalescer
    # True once a runtime delivery enabled the coalescer: the runner then outlives
    # each delivery and `_stop_producer` leaves the producer and the pending
    # republish to the window and to `close_runtime_resources`.
    _kept_across_deliveries: bool = False

    _table_delegation: str

    def _upsert_set_pairs(self, table: str, update_cols: list[str]) -> list[str]:
        """``DO UPDATE SET`` pairs; the delegation table keeps a stored experiment label (OMN-24874).

        The read-then-write keep step cannot see a terminal that another worker
        writes between its read and its write, and that race made a synthetic
        run read organic and count in the totals, so the statement keeps it.
        """
        pairs = [f"{c} = EXCLUDED.{c}" for c in update_cols]
        if table == self._table_delegation and "data_source" in update_cols:
            pairs[update_cols.index("data_source")] = (
                f"data_source = CASE WHEN {table}.data_source = "
                f"'{DATA_SOURCE_EXPERIMENT}' AND EXCLUDED.data_source = "
                f"'{DATA_SOURCE_REAL}' THEN {table}.data_source "
                "ELSE EXCLUDED.data_source END"
            )
        return pairs

    async def run(self) -> None:
        if self._coalescer.window_s is not None:
            self._coalescer.enable()
        await super().run()

    async def project_runtime_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Apply one runtime delivery with the aggregate republish off its commit path."""
        if self._coalescer.window_s is not None and not self._coalescer.enabled:
            self._coalescer.enable()
        self._kept_across_deliveries = self._coalescer.enabled
        return await super().project_runtime_event(topic, data, meta)

    async def close_runtime_resources(self) -> None:
        # Publish what the window still holds while the pools are open, then let
        # the pools and the producer go.
        self._kept_across_deliveries = False
        await self._coalescer.drain()
        await super().close_runtime_resources()

    async def _stop_producer(self) -> None:
        # A delivery that returns on a kept runner leaves the producer and the
        # coalescer to the window: draining here would put the aggregate read
        # back on every commit, and stopping the producer would close it under
        # a flush in flight.
        if self._kept_across_deliveries:
            return
        # Every exit of run and shutdown stops the producer: publish what the
        # coalescer still holds first.
        await self._coalescer.drain()
        await super()._stop_producer()
