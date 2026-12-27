# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The in-memory backend, the default: fixtures for the manifest, the broker's lag, the sample and the listener probe."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    ModelWorkLedgerLateWriter,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_chain_canary import (
    ModelCanaryRun,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_effects_held import (
    ModelEffectsGroupReading,
    ModelEscalationBrief,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    ModelDevImageReadings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    CanaryRunsUnreadableError,
    DevImageSourceUnreadableError,
    EffectsGroupReadError,
    GroupNeverCommittedError,
    GroupUnreadableError,
    HeartbeatUnreadableError,
    HygieneSourceUnreadableError,
    LaneDispatchError,
    ListenerRefusedError,
    ListenerUnresolvableError,
    ManifestUnreachableError,
    ManifestUnreadableError,
    ProjectionUnreadableError,
    RunRecordUnwritableError,
    UnitStateUnreadableError,
)


class InMemoryManifest:
    """Serves one manifest payload, or refuses with ``unreadable`` or, as an endpoint that is down, ``unreachable``."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = payload
        self.unreadable: str | None = None
        self.unreachable: str | None = None

    def read(self) -> Mapping[str, Any]:
        if self.unreachable is not None:
            raise ManifestUnreachableError(self.unreachable)
        if self.unreadable is not None:
            raise ManifestUnreadableError(self.unreadable)
        return self.payload


class InMemoryManifestCache:
    def __init__(self, entry: tuple[Mapping[str, Any], datetime] | None = None) -> None:
        self.entry = entry

    def load(self) -> tuple[Mapping[str, Any], datetime] | None:
        return self.entry

    def save(self, manifest: Mapping[str, Any], fetched_at: datetime) -> None:
        self.entry = (dict(manifest), fetched_at)


class InMemoryLag:
    """Total lag per group; a group in ``never_committed`` or ``refused`` raises its typed error."""

    def __init__(self, lags: Mapping[str, int]) -> None:
        self.lags: dict[str, int] = dict(lags)
        self.never_committed: set[str] = set()
        self.refused: dict[str, str] = {}

    def total_lag(self, group: str) -> int:
        if group in self.refused:
            raise GroupUnreadableError(self.refused[group])
        if group in self.never_committed or group not in self.lags:
            raise GroupNeverCommittedError(
                f"group {group} holds no committed offset on any partition"
            )
        return self.lags[group]


class InMemorySamples:
    def __init__(self, sample: Mapping[str, int] | None = None) -> None:
        self.sample: dict[str, int] | None = None if sample is None else dict(sample)

    def load(self) -> dict[str, int] | None:
        return None if self.sample is None else dict(self.sample)

    def save(self, sample: Mapping[str, int]) -> None:
        self.sample = dict(sample)


class InMemoryGrowthStreaks:
    def __init__(self, streaks: Mapping[str, int] | None = None) -> None:
        self.streaks: dict[str, int] = dict(streaks or {})

    def load(self) -> dict[str, int]:
        return dict(self.streaks)

    def save(self, streaks: Mapping[str, int]) -> None:
        self.streaks = dict(streaks)


class InMemoryRunRecords:
    """Keeps the appended run records in a list; ``unwritable`` makes the next append refuse."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.unwritable: str | None = None

    def append(self, record: Mapping[str, Any]) -> None:
        if self.unwritable is not None:
            raise RunRecordUnwritableError(self.unwritable)
        self.records.append(dict(record))


class InMemoryEffectsGroups:
    """Serves the readings it holds, or refuses with ``unreadable``."""

    def __init__(self, readings: tuple[ModelEffectsGroupReading, ...]) -> None:
        self.readings = readings
        self.unreadable: str | None = None

    def read(self) -> tuple[ModelEffectsGroupReading, ...]:
        if self.unreadable is not None:
            raise EffectsGroupReadError(self.unreadable)
        return self.readings


class InMemoryHeldState:
    def __init__(self, state: Mapping[str, str] | None = None) -> None:
        self.state: dict[str, str] = dict(state or {})

    def load(self) -> dict[str, str]:
        return dict(self.state)

    def save(self, state: Mapping[str, str]) -> None:
        self.state = dict(state)


class InMemoryDispatcher:
    """Records every brief it is given instead of starting a lane; ``refuse`` makes it raise."""

    def __init__(self) -> None:
        self.briefs: list[ModelEscalationBrief] = []
        self.refuse: str | None = None

    def dispatch(self, brief: ModelEscalationBrief) -> None:
        if self.refuse is not None:
            raise LaneDispatchError(self.refuse)
        self.briefs.append(brief)


class InMemoryListenerProbe:
    """Answers the addresses in ``answering``; a listed failure raises its typed error, any other address refuses."""

    def __init__(self, answering: Collection[str] = ()) -> None:
        self.answering = set(answering)
        self.unresolvable: dict[str, str] = {}
        self.refused: dict[str, str] = {}
        self.calls: list[str] = []

    def probe(self, host: str, port: int, timeout: float) -> None:
        address = f"{host}:{port}"
        self.calls.append(address)
        if address in self.unresolvable:
            raise ListenerUnresolvableError(self.unresolvable[address])
        if address in self.refused:
            raise ListenerRefusedError(self.refused[address])
        if address not in self.answering:
            raise ListenerRefusedError(f"{address} is not a fixture address")


class InMemoryHeartbeatSource:
    """Serves one heartbeat document, or refuses as an agent that cannot be read."""

    def __init__(
        self, document: Mapping[str, Any] | None = None, error: str | None = None
    ) -> None:
        self.document = document
        self.error = error
        self.reads = 0

    def read(self) -> Mapping[str, Any]:
        self.reads += 1
        if self.error is not None or self.document is None:
            raise HeartbeatUnreadableError(self.error or "no heartbeat document")
        return self.document


class InMemoryUnitStateSource:
    """Serves one USER-scope unit state pair, or refuses as a unit that cannot be read."""

    def __init__(
        self,
        load_state: str = "loaded",
        active_state: str = "active",
        error: str | None = None,
    ) -> None:
        self.load_state = load_state
        self.active_state = active_state
        self.error = error
        self.reads = 0

    def read(self) -> tuple[str, str]:
        self.reads += 1
        if self.error is not None:
            raise UnitStateUnreadableError(self.error)
        return self.load_state, self.active_state


class InMemoryDevImageSource:
    """Serves one set of dev image readings, or refuses as the named source (``registry``, ``workloads``, ``merge``) that cannot be read."""

    def __init__(
        self,
        readings: ModelDevImageReadings | None = None,
        unreadable: str | None = None,
    ) -> None:
        self.readings = readings
        self.unreadable = unreadable
        self.reads = 0

    def read(self) -> ModelDevImageReadings:
        self.reads += 1
        if self.unreadable is not None:
            raise DevImageSourceUnreadableError(self.unreadable, "injected: unreadable")
        if self.readings is None:
            raise DevImageSourceUnreadableError("workloads", "no readings were given")
        return self.readings


class InMemoryHygieneLastRunSource:
    """Serves per-host hygiene readings, or refuses as an unreachable host.

    Each key in *readings* is a host name; the value is ``(missing, mtime, host_now)``.
    Hosts listed in *unreachable* raise ``HygieneSourceUnreadableError``.
    """

    def __init__(
        self,
        readings: Mapping[str, tuple[bool, int, int]] | None = None,
        unreachable: Mapping[str, str] | None = None,
    ) -> None:
        self.readings: dict[str, tuple[bool, int, int]] = dict(readings or {})
        self.unreachable: dict[str, str] = dict(unreachable or {})
        self.reads: list[str] = []

    def read(self, host: str) -> tuple[bool, int, int]:
        self.reads.append(host)
        if host in self.unreachable:
            raise HygieneSourceUnreadableError(host, self.unreachable[host])
        if host not in self.readings:
            raise HygieneSourceUnreadableError(host, "no fixture for host")
        return self.readings[host]


class InMemoryCanaryRunSource:
    """Serves the canary workflow's runs, or refuses as a surface that cannot be read."""

    def __init__(
        self, runs: Sequence[ModelCanaryRun] = (), error: str | None = None
    ) -> None:
        self.runs: tuple[ModelCanaryRun, ...] = tuple(runs)
        self.error = error

    def read(self) -> tuple[ModelCanaryRun, ...]:
        if self.error is not None:
            raise CanaryRunsUnreadableError(self.error)
        return self.runs


class InMemoryProjectionNewest:
    """The projection's newest row_ts, None for a window that holds none, or a refusal."""

    def __init__(
        self,
        newest: datetime | None = None,
        error: str | None = None,
        rows: tuple[tuple[str, datetime, datetime], ...] = (),
    ) -> None:
        self.newest_row = newest
        self.error = error
        #: (writer, the row's own stamp, the stored time).
        self.rows = rows
        self.late_error: str | None = None
        self.since_calls: list[datetime] = []

    def newest(self, since: datetime) -> datetime | None:
        self.since_calls.append(since)
        if self.error is not None:
            raise ProjectionUnreadableError(self.error)
        return self.newest_row

    def late_writers(
        self, since: datetime, over_seconds: float
    ) -> tuple[ModelWorkLedgerLateWriter, ...]:
        if self.late_error is not None:
            raise ProjectionUnreadableError(self.late_error)
        delays: dict[str, list[float]] = {}
        for writer, row_ts, stored in self.rows:
            delay = (stored - row_ts).total_seconds()
            if stored >= since and delay > over_seconds:
                delays.setdefault(writer, []).append(delay)
        return tuple(
            ModelWorkLedgerLateWriter(
                writer=writer, rows=len(found), max_delay_seconds=max(found)
            )
            for writer, found in sorted(
                delays.items(), key=lambda item: (-len(item[1]), item[0])
            )
        )


__all__ = [
    "InMemoryCanaryRunSource",
    "InMemoryDevImageSource",
    "InMemoryDispatcher",
    "InMemoryEffectsGroups",
    "InMemoryGrowthStreaks",
    "InMemoryHeartbeatSource",
    "InMemoryHeldState",
    "InMemoryHygieneLastRunSource",
    "InMemoryLag",
    "InMemoryListenerProbe",
    "InMemoryManifest",
    "InMemoryManifestCache",
    "InMemoryProjectionNewest",
    "InMemoryRunRecords",
    "InMemorySamples",
    "InMemoryUnitStateSource",
]
