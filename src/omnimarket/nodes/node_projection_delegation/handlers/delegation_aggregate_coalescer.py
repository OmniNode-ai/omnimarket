# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Coalesced republish of whole-table aggregate snapshots (OMN-22874).

A projection writer that republishes whole-table views after each write holds
every offset commit behind that read. This coalescer marks a tenant dirty per
write and publishes each dirty tenant at most once per interval, off the
commit path. The interval comes from the settings store (OMN-23369). The
snapshot is latest-wins, so a reader loses at most one interval of freshness.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.delegation_republish_interval import (
    load_republish_interval_s,
)

logger = logging.getLogger(__name__)

PublishFn = Callable[..., Awaitable[None]]


class AggregateCoalescer:
    """Marks tenants dirty and flushes them once per interval."""

    def __init__(
        self,
        publish: PublishFn,
        read_window_s: Callable[[], float] = load_republish_interval_s,
    ) -> None:
        #: Seconds between publishes of one tenant; None until first read.
        self.window_s: float | None = None
        self._read_window_s = read_window_s
        self.enabled = False
        self._publish = publish
        self._dirty: dict[str, MessageMeta] = {}
        self._task: asyncio.Task[None] | None = None
        self._flush_now = asyncio.Event()
        self._draining = False

    def enable(self) -> None:
        """Defer the republish off the commit path."""
        self.enabled = True

    async def _interval_s(self) -> float:
        """The stored interval, read off the commit path and off the loop.

        Only a stored interval is kept. With no record, or a read that fails,
        this pass publishes without waiting and the next one asks again, so a
        record written later needs no restart and a store outage never fails a
        delivery.
        """
        if self.window_s is not None:
            return self.window_s
        try:
            interval_s = await asyncio.to_thread(self._read_window_s)
        except NodeOverlayError as err:
            logger.error("OMN-23369: republish interval unread: %s", err)
            return 0.0
        if interval_s > 0:
            self.window_s = interval_s
        return interval_s

    def mark_dirty(self, meta: MessageMeta, *, tenant: str) -> None:
        """Newest ``meta`` per tenant wins; schedule the one flush."""
        self._dirty[tenant] = meta
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._flush_loop())

    async def _flush_loop(self) -> None:
        while self._dirty:
            interval_s = await self._interval_s()
            if not self._draining:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._flush_now.wait(), timeout=interval_s)
            await self._flush_once()
            if self._draining:
                return

    async def _flush_once(self) -> None:
        """One pass over the dirty tenants; a failed tenant stays dirty."""
        pending, self._dirty = self._dirty, {}
        for tenant, meta in pending.items():
            try:
                await self._publish(meta, tenant=tenant)
            except Exception as err:
                logger.error(
                    "OMN-22874: aggregate republish failed for tenant %s "
                    "(will retry): %s",
                    tenant,
                    err,
                )
                self._dirty.setdefault(tenant, meta)

    async def drain(self) -> None:
        """Publish whatever is pending now, one pass, without waiting."""
        self._draining = True
        self._flush_now.set()
        try:
            if self._task is not None and not self._task.done():
                await self._task
            elif self._dirty:
                await self._flush_once()
        finally:
            self._draining = False
            self._flush_now.clear()
