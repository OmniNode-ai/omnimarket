# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Activity slots that follow the stored batch width (OMN-28340).

A worker's fixed slot count is set when it starts; the width is a stored limit the next run must use, so the slot
supplier asks for it at each reservation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from temporalio.worker import (
    CustomSlotSupplier,
    SlotMarkUsedContext,
    SlotPermit,
    SlotReleaseContext,
    SlotReserveContext,
)


class BatchWidthSlots(CustomSlotSupplier):
    """At most ``width()`` activities at once, ``width()`` read at each reservation."""

    def __init__(self, width: Callable[[], int], *, recheck_s: float) -> None:
        self._width = width
        # How often a waiting reservation looks again.
        self._recheck_s = recheck_s
        self.in_use = 0

    async def reserve_slot(self, ctx: SlotReserveContext) -> SlotPermit:
        while (permit := self.try_reserve_slot(ctx)) is None:
            await asyncio.sleep(self._recheck_s)
        return permit

    def try_reserve_slot(self, ctx: SlotReserveContext) -> SlotPermit | None:
        if self.in_use >= self._width():
            return None
        self.in_use += 1
        return SlotPermit()

    def mark_slot_used(self, ctx: SlotMarkUsedContext) -> None:
        return None

    def release_slot(self, ctx: SlotReleaseContext) -> None:
        self.in_use -= 1
