# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one slot-keyed read both board steps share: serve the newest held read while a slot's run is unfinished (OMN-26241).

A scheduled source (a cron's workflow runs) is current for a slot once a run at or after the slot has finished. Until then the
source answers the same thing every cycle, so reading it each cycle only spends seconds. ``read_through_slot`` keeps the newest read
of the source under one key. A held read that is current for the slot is a hit. A held read that is not, but was taken less than the
contract's ``pending_recheck_seconds`` ago, is returned marked pending with its own read time and the source is not read. Otherwise the
source is read and the read stored. So the source is read at most once per interval until the slot's run finishes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.model_source_read_cache import (
    EnumSourceCacheOutcome,
    ModelSourceCacheKey,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader import (
    CachedSourceReader,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader_factory import (
    OWN_CONTRACT,
)

# The key's revision: the newest read of the source, whatever slot it was taken in.
NEWEST_REVISION = "newest"


def declared_runtime_int(name: str, contract_path: Path = OWN_CONTRACT) -> int:
    """One integer of the contract's runtime block (``pending_recheck_seconds``, ``red_after_empty_cycles``)."""
    runtime = yaml.safe_load(contract_path.read_text(encoding="utf-8"))["runtime"]
    return int(runtime[name])


@dataclass(frozen=True)
class SlotReadShape[T]:
    """What a step's read value must answer for the helper."""

    is_current: Callable[[T, datetime], bool]
    is_storable: Callable[[T], bool]
    read_time: Callable[[T], datetime]
    mark_pending: Callable[[T], T]
    stamp: Callable[[T, datetime], T]


def read_through_slot[T](
    cache: CachedSourceReader,
    *,
    source_id: str,
    params: dict[str, object],
    slot: datetime,
    fetch: Callable[[], T],
    encode: Callable[[T], str],
    decode: Callable[[str], T],
    shape: SlotReadShape[T],
    now: Callable[[], datetime],
    recheck_seconds: int,
) -> T:
    """The source's read for ``slot``: held current, held pending (re-check not yet due), or freshly read and stored."""
    key = ModelSourceCacheKey(
        source_id=source_id,
        params_digest=ModelSourceCacheKey.digest(params),
        revision=NEWEST_REVISION,
    )

    def held(value: Any) -> bool:
        if not shape.is_storable(value):
            return False
        if shape.is_current(value, slot):
            return True
        return (now() - shape.read_time(value)).total_seconds() < recheck_seconds

    value, outcome = cache.read(
        key,
        fetch,
        encode,
        decode,
        usable=held,
        store_if=shape.is_storable,
    )
    if outcome != EnumSourceCacheOutcome.HIT:
        return value
    if shape.is_current(value, slot):
        # Current by its content (a finished run at or after the slot): it carries this cycle's read time.
        return shape.stamp(value, now())
    return shape.mark_pending(value)
