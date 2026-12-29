# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publish port of the host disk reading and its in-memory default (OMN-23865)."""

from __future__ import annotations

from typing import NamedTuple, Protocol

from pydantic import BaseModel


class ProtocolHostDiskPublisher(Protocol):
    """Sends one event on one topic and returns once the bus accepted it; raises when the bus refused it."""

    def publish(self, topic: str, event: BaseModel) -> None: ...


class InMemoryHostDiskPublisher:
    """Keeps the events it is given with their topic; ``refuse`` makes every publish raise, as a refused broker does."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.published: list[tuple[str, BaseModel]] = []
        self._refuse = refuse

    def publish(self, topic: str, event: BaseModel) -> None:
        if self._refuse:
            raise ConnectionError("publish refused by the in-memory bus")
        self.published.append((topic, event))


class LaneCapStoreError(RuntimeError):
    """The host's lane cap could not be read or written; the message says why."""


class LaneCap(NamedTuple):
    """The host row's cap (None: none stored) and the revision of the record it was read from."""

    cap: int | None
    revision: int


class ProtocolLaneCapStore(Protocol):
    """A host's lane cap in the settings store."""

    def read(self, host_name: str) -> LaneCap: ...

    def set(self, host_name: str, cap: int, expected_revision: int) -> None: ...


__all__: list[str] = [
    "InMemoryHostDiskPublisher",
    "LaneCap",
    "LaneCapStoreError",
    "ProtocolHostDiskPublisher",
    "ProtocolLaneCapStore",
]
