# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host capacity advertisement store for the host hygiene orchestrator (OMN-24610)."""

from __future__ import annotations

import threading
from collections import OrderedDict

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)


class HostAdvertisementStore:
    """Thread-safe, bounded store of the newest advertisement per host.

    It satisfies ProtocolHostAdvertisementSource, so AdvertisedHostHoldReader reads
    the holds straight from it. A restart starts it empty and the next cadence of each
    host's lab-work serve refills it.
    """

    name = "host-hygiene-advertisements"

    def __init__(self, max_hosts: int) -> None:
        self._max_hosts = max_hosts
        self._lock = threading.Lock()
        self._newest: OrderedDict[str, ModelHostCapacityAdvertisement] = OrderedDict()

    def record(self, advertisement: ModelHostCapacityAdvertisement) -> None:
        """Keep ``advertisement`` when it is the host's newest."""
        with self._lock:
            host = advertisement.host_name
            previous = self._newest.get(host)
            if (
                previous is not None
                and advertisement.advertised_at <= previous.advertised_at
            ):
                return
            self._newest[host] = advertisement
            self._newest.move_to_end(host)
            while len(self._newest) > self._max_hosts:
                self._newest.popitem(last=False)

    def read_advertisements(self) -> tuple[ModelHostCapacityAdvertisement, ...]:
        with self._lock:
            return tuple(self._newest.values())

    def clear(self) -> None:
        with self._lock:
            self._newest.clear()


__all__: list[str] = ["HostAdvertisementStore"]
