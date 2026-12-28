# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Pure least-busy pick over a load snapshot (OMN-26534).

The spread pick of ``backend_placement`` shares a rung's traffic by a stable hash
of the correlation id and reads no load, so a request can queue behind a busy
model server while a peer serving the same model sits idle. This is the pick
that reads the load: given the group's ``backend_ref`` list in declaration order
and a snapshot, it names the member with a free place and the fewest waiting
requests.
"""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)


def pick_least_busy_index(
    backend_refs: Sequence[str], load: ModelEndpointLoadSnapshot | None
) -> int | None:
    """Index of the readable member with a free place, then fewest waiting, then fewest running.

    A member whose house places are all taken (slot count less the customer reserve) ranks behind any member that is
    not, because the request would wait on it while the reserved slot sat free (OMN-18925).

    Running decides between members nobody waits on: a server with every slot taken
    reads 0 waiting until one more request arrives, and that request waits (OMN-28167).
    A member the snapshot does not name, or names with no reading, is skipped,
    so an unreachable or unhealthy endpoint is never chosen while another can be
    read. A server that does not say what it is running counts as running nothing. Ties resolve in declaration order (the earliest index wins). Returns
    ``None`` when there is no snapshot or no member is readable, and the caller
    keeps its existing pick: a blind snapshot never fails a request.
    """
    if load is None:
        return None
    best: int | None = None
    best_load = (False, 0, 0)
    for index, ref in enumerate(backend_refs):
        reading = load.load_of(ref)
        if reading is None or reading.waiting is None:
            continue
        load_now = (reading.full, reading.waiting, reading.running or 0)
        if best is None or load_now < best_load:
            best, best_load = index, load_now
    return best


def pick_idle_index(
    rung_ref: str, backend_refs: Sequence[str], load: ModelEndpointLoadSnapshot | None
) -> int | None:
    """Index of the first idle member of ``backend_refs`` while ``rung_ref`` is busy (OMN-19215).

    Busy is a readable rung with a request running or waiting; idle is a readable member
    with neither. ``None`` otherwise, so an idle or unread rung keeps the request.
    """
    if load is None:
        return None
    rung = load.load_of(rung_ref)
    if rung is None or rung.waiting is None or rung.waiting + (rung.running or 0) == 0:
        return None
    for index, ref in enumerate(backend_refs):
        reading = load.load_of(ref)
        if reading is not None and reading.waiting == 0 and not reading.running:
            return index
    return None


__all__: list[str] = ["pick_idle_index", "pick_least_busy_index"]
