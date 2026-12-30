# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each caller's share of node_work_ledger_query_effect (OMN-24239).

One lane reading single tickets over long windows, up to six at a time, took every request slot and
pushed other callers' held windows out. A caller is the lane named in the request's ``sender``
(``reader:<name>@<lane>``, so a lane's readers count together), else the whole sender; requests that
name no sender are one caller. The bound on a caller's reads in flight is the contract's
``work_ledger_query.caller_share.max_reads_in_flight``, always below the node's
``consume_concurrency``, so one caller cannot hold every slot.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)


def caller_of(sender: str | None) -> str:
    """The caller a request counts against."""
    if not sender:
        return "unnamed"
    return sender.rpartition("@")[2] or sender


def load_caller_max_reads(contract_path: Path) -> int:
    """The contract's reads in flight per caller: positive and below the node's concurrency."""
    contract = read_contract(contract_path)
    section = (contract.get("work_ledger_query") or {}).get("caller_share") or {}
    value = section.get("max_reads_in_flight")
    total = (contract.get("consume_concurrency") or {}).get("max_in_flight_records")
    if not isinstance(total, int) or type(value) is not int or not 1 <= value < total:
        raise ValueError(
            "work_ledger_query.caller_share.max_reads_in_flight must be an int from 1 "
            "to one below consume_concurrency.max_in_flight_records"
        )
    return value


class CallerShare:
    """A thread-safe count of each caller's reads in flight."""

    def __init__(self, max_reads_in_flight: int) -> None:
        self.max_reads_in_flight = max_reads_in_flight
        self._lock = threading.Lock()
        self._in_flight: Counter[str] = Counter()

    @contextmanager
    def lease(self, caller: str) -> Iterator[bool]:
        """True when the caller is within its share; False, holding nothing, when it is not."""
        with self._lock:
            granted = self._in_flight[caller] < self.max_reads_in_flight
            if granted:
                self._in_flight[caller] += 1
        try:
            yield granted
        finally:
            if granted:
                with self._lock:
                    self._in_flight[caller] -= 1
                    if not self._in_flight[caller]:
                        del self._in_flight[caller]


_MEMBERS: dict[Path, CallerShare] = {}
_MEMBERS_LOCK = threading.Lock()


def member_caller_share(contract_path: Path) -> CallerShare:
    """This process's one share count for the contract, whichever route's handler asks."""
    with _MEMBERS_LOCK:
        member = _MEMBERS.get(contract_path)
        if member is None:
            member = CallerShare(load_caller_max_reads(contract_path))
            _MEMBERS[contract_path] = member
        return member


def eviction_key(
    owners: Mapping[tuple[object, ...], str], age: Mapping[tuple[object, ...], float]
) -> tuple[object, ...]:
    """The held entry to drop: the oldest one of whichever caller holds the most.

    A caller that floods the cache holds the most, so it drops its own copies and another caller's
    stays. Callers that hold equally many give up the oldest of them all.
    """
    held = Counter(owners.values())
    most = max(held.values())
    return min(
        (key for key, owner in owners.items() if held[owner] == most),
        key=lambda key: age.get(key, 0.0),
    )


__all__ = [
    "CallerShare",
    "caller_of",
    "eviction_key",
    "load_caller_max_reads",
    "member_caller_share",
]
