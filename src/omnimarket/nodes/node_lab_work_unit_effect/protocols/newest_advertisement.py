# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest advertisement of each host, carrying the host's drain mark (OMN-24489).

The one fold every reader of the drain mark uses: the drain store, pool placement, the pool snapshot and ``lab-work hosts``.

A host may run one lab work service per bus lane. A drain command reaches only the service on the lane it travels on; the other
service's advertisements are mirrored beside it without the mark. The two interleave, so the newest advertisement alone shows
the mark on one beat and not on the next. The mark counts while any of the host's advertisements of the last two beats
carries it, so an undrained host reads draining for at most two beats more.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    DRAINING_UNTIL_TOOL_PREFIX,
    draining_until_from_tools,
)

#: Each service advertises once per cadence, so two beats hold at least one advertisement of every live service.
MARK_BEATS = 2


def newest_per_host(
    advertisements: Iterable[ModelHostCapacityAdvertisement],
) -> list[ModelHostCapacityAdvertisement]:
    """The newest advertisement of each host, ordered by host name, with the newest drain mark of its last two beats."""
    by_host: dict[str, list[ModelHostCapacityAdvertisement]] = {}
    for ad in advertisements:
        by_host.setdefault(ad.host_name, []).append(ad)
    return [_with_mark(by_host[name]) for name in sorted(by_host)]


def _with_mark(
    ads: list[ModelHostCapacityAdvertisement],
) -> ModelHostCapacityAdvertisement:
    """One host's newest advertisement; a mark only an older one carries is added to a copy of its tools."""
    newest = max(ads, key=lambda ad: ad.advertised_at)
    since = newest.advertised_at - timedelta(
        seconds=MARK_BEATS * newest.cadence_seconds
    )
    marked = [
        ad
        for ad in ads
        if ad.advertised_at > since and draining_until_from_tools(ad.tools) is not None
    ]
    if not marked or newest in marked:
        return newest
    holder = max(marked, key=lambda ad: ad.advertised_at)
    mark = next(
        tool for tool in holder.tools if tool.startswith(DRAINING_UNTIL_TOOL_PREFIX)
    )
    return newest.model_copy(update={"tools": [*newest.tools, mark]})


__all__ = ["MARK_BEATS", "newest_per_host"]
