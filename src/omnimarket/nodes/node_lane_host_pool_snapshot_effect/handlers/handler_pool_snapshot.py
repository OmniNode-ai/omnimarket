# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane host pool snapshot step of the lane start and floor fill workflow (OMN-23664).

One tick: read the host advertisements, host table, running lanes, and accounts from the
declared sources, build the pool snapshot and record, and write them to the store.
A source that cannot read ends in the typed failed event and replaces no earlier record.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import yaml
from omnibase_spi.contracts.services import (
    ModelLaneHostPoolReading,
    ModelLaneHostPoolSnapshot,
)
from pydantic import BaseModel

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    draining_until_from_tools,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_budget import (
    StepRead,
    trace,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_ports import (
    InMemoryHostAccountsSource,
    InMemoryHostAdvertisementSource,
    InMemoryHostTableSource,
    InMemoryPoolSnapshotPublisher,
    InMemoryPoolSnapshotStore,
    InMemoryRunningLanesSource,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_refusals import (
    ACCOUNTS_UNREAD_PREFIX,
    OPEN_CLAIMS_UNREAD_PREFIX,
    OPEN_CLAIMS_UNREAD_PROVENANCE,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.snapshot_errors import (
    PoolSnapshotReadTimedOutError,
    PoolSnapshotSourceError,
    PoolSnapshotStepSlowError,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot import (
    EnumPoolSnapshotFailureReason,
    EnumPoolSnapshotStatus,
    ModelHostAccounts,
    ModelPoolHostRow,
    ModelPoolSnapshotFailedEvent,
    ModelPoolSnapshotRecord,
    ModelPoolSnapshotRequest,
    ModelPoolSnapshotResult,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot_overlay import (
    ModelPoolSnapshotOverlay,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.protocols.protocol_pool_snapshot import (
    ProtocolHostAccountsSource,
    ProtocolHostAdvertisementSource,
    ProtocolHostTableSource,
    ProtocolPoolSnapshotPublisher,
    ProtocolPoolSnapshotStore,
    ProtocolPreloadablePublisher,
    ProtocolRunningLanesSource,
)

_OVERLAY_PATH = Path(__file__).resolve().parents[1] / "overlay.example.yaml"


def default_overlay() -> ModelPoolSnapshotOverlay:
    """The node's shipped example overlay: the in-memory default when none is injected."""
    return ModelPoolSnapshotOverlay.model_validate(
        yaml.safe_load(_OVERLAY_PATH.read_text(encoding="utf-8"))
    )


def _age_seconds(ad: ModelHostCapacityAdvertisement, read_at: datetime) -> float:
    """Seconds between the advertisement and the read time."""
    return (read_at - ad.advertised_at).total_seconds()


def build_pool_snapshot(
    rows: tuple[ModelLabHostRow, ...],
    ads: tuple[ModelHostCapacityAdvertisement, ...],
    lanes: dict[str, int],
    accounts: tuple[ModelHostAccounts, ...],
    overlay: ModelPoolSnapshotOverlay,
    read_at: datetime,
    open_claims_unread: str | None = None,
) -> tuple[ModelLaneHostPoolSnapshot, tuple[ModelPoolHostRow, ...]]:
    """Build the pool snapshot and per-host rows from the read sources.

    ``open_claims_unread`` is the reason the open claims were not read (with no last good claims standing): every host that would
    otherwise admit lanes then carries an ``open-claims-unread`` refusal, because its running lanes are unknown and a free figure
    built on zero running lanes would be a guess. Every other part of the row (accounts, away state, advertisement) is as read.
    """
    ad_by_host: dict[str, ModelHostCapacityAdvertisement] = {}
    for candidate in ads:
        held = ad_by_host.get(candidate.host_name)
        if held is None or candidate.advertised_at > held.advertised_at:
            ad_by_host[candidate.host_name] = candidate
    acc_by_host = {a.host: a for a in accounts}

    host_rows: list[ModelPoolHostRow] = []
    readings: list[ModelLaneHostPoolReading] = []

    for row in sorted(rows, key=lambda r: r.name):
        ad: ModelHostCapacityAdvertisement | None = ad_by_host.get(row.name)
        acc = acc_by_host.get(row.name)
        accounts_usable = acc.usable if acc else ()
        accounts_limited = acc.limited if acc else ()

        away = not row.available
        away_reason = (row.unavailable_reason or "unavailable") if away else None

        if row.cap is not None:
            declared_slots = row.cap
        elif ad is not None:
            declared_slots = max(1, ad.cores // overlay.cores_per_lane)
        else:
            declared_slots = 0

        running_lanes = lanes.get(row.name, 0)

        refusal: str | None = None
        accounts_unread = False
        if away:
            refusal = f"away: {away_reason}"
        elif ad is None:
            refusal = "no-advertisement"
        elif _age_seconds(ad, read_at) > overlay.advertisement_max_age_seconds:
            refusal = f"advertisement-stale: {int(_age_seconds(ad, read_at))}s > {overlay.advertisement_max_age_seconds}s"
        elif ad.capacity_refusal:
            refusal = f"capacity: {ad.capacity_refusal}"
        elif (
            until := draining_until_from_tools(ad.tools)
        ) is not None and read_at < until:
            refusal = f"draining: until {until.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        elif acc and acc.unread_reason:
            refusal = f"{ACCOUNTS_UNREAD_PREFIX}: {acc.unread_reason}"
            accounts_unread = True
        elif not accounts_usable:
            refusal = "no-usable-account"
        elif row.contributor and not row.lane_ready:
            refusal = f"lane-not-ready: {row.lane_not_ready_reason or 'not ready'}"
        elif open_claims_unread is not None:
            refusal = f"{OPEN_CLAIMS_UNREAD_PREFIX}: {open_claims_unread}"

        free_slots: int | None
        if accounts_unread:
            # The accounts read failed: the host's free slots are unknown. Zero would read as a full host.
            free_slots = None
        elif refusal is not None:
            free_slots = 0
        else:
            free_slots = max(0, declared_slots - running_lanes)

        host_rows.append(
            ModelPoolHostRow(
                host=row.name,
                declared_slots=declared_slots,
                running_lanes=running_lanes,
                free_slots=free_slots,
                accounts_usable=accounts_usable,
                accounts_limited=accounts_limited,
                away=away,
                away_reason=away_reason,
                refusal=refusal,
                advertised_at=ad.advertised_at if ad else None,
                accounts_unread=accounts_unread,
            )
        )

        engines = overlay.engines
        if row.codex:
            engines = (*engines, overlay.codex_engine)
        if not accounts_usable:
            engines = ()

        if (
            ad is None
            or _age_seconds(ad, read_at) > overlay.advertisement_max_age_seconds
        ):
            rank_free = None
            mem_avail_gb = 0.0
        else:
            # Free cores less the table penalty, the rank the old runner's reading gave a host.
            rank_free = ad.cores - ad.load1 - row.penalty * ad.cores
            mem_avail_gb = ad.mem_available_bytes / 2**30

        readings.append(
            ModelLaneHostPoolReading(
                name=row.name,
                target=row.target,
                local=row.local,
                engines=engines,
                lane_admission_refusal=refusal,
                codex_refusal=None,
                # The shared reading model holds an integer: an unread host publishes 0 here and the marker is its
                # unread-accounts admission refusal, which every reader already treats as no lane on this host.
                lane_slots=free_slots or 0,
                lane_cap=declared_slots,
                placed=running_lanes,
                rank_free=rank_free,
                mem_avail_gb=mem_avail_gb,
                contributor=row.contributor,
                bus_lane=row.lane_binding or row.ledger_bus_lane,
                lane_ready=row.lane_ready or not row.contributor,
                lane_not_ready_reason=row.lane_not_ready_reason,
            )
        )

    limited_hosts = tuple(
        r.host for r in host_rows if r.accounts_limited and not r.accounts_usable
    )
    snapshot = ModelLaneHostPoolSnapshot(
        readings=tuple(readings),
        limited_hosts=limited_hosts,
        auth_expired_hosts=(),
        codex_limited_hosts=(),
        launching_venv_hash=None,
    )
    return snapshot, tuple(host_rows)


class HandlerPoolSnapshot:
    """Read the pool sources, build the snapshot, and write it to the store.

    Every port is injected in tests and by the composed workflow. Without one,
    the handler builds the in-memory default: the shipped example overlay and
    the empty in-memory ports.
    """

    def __init__(
        self,
        *,
        overlay: ModelPoolSnapshotOverlay | None = None,
        advertisement_source: ProtocolHostAdvertisementSource | None = None,
        host_table_source: ProtocolHostTableSource | None = None,
        lanes_source: ProtocolRunningLanesSource | None = None,
        accounts_source: ProtocolHostAccountsSource | None = None,
        store: ProtocolPoolSnapshotStore | None = None,
        publisher: ProtocolPoolSnapshotPublisher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        elapsed_before_seconds: float = 0.0,
    ) -> None:
        self._overlay = default_overlay() if overlay is None else overlay
        self._advertisement_source = (
            InMemoryHostAdvertisementSource(())
            if advertisement_source is None
            else advertisement_source
        )
        self._host_table_source = (
            InMemoryHostTableSource(())
            if host_table_source is None
            else host_table_source
        )
        self._lanes_source = (
            InMemoryRunningLanesSource({}) if lanes_source is None else lanes_source
        )
        self._accounts_source = (
            InMemoryHostAccountsSource(())
            if accounts_source is None
            else accounts_source
        )
        self._store = InMemoryPoolSnapshotStore() if store is None else store
        self._publisher = (
            InMemoryPoolSnapshotPublisher() if publisher is None else publisher
        )
        self._clock = clock
        self._monotonic = monotonic
        # What the process spent before the handler started (the interpreter, the imports, the ports): the budget runs from the
        # process start, because the unit's run limit does (OMN-23664, measured 7 to 15 s on a loaded host).
        self._elapsed_before = elapsed_before_seconds
        self._publish_deadline = self._monotonic() + 1e9
        self._read_deadline = self._publish_deadline
        self._publisher_load: StepRead[None] | None = None

    def handle(self, request: ModelPoolSnapshotRequest) -> ModelPoolSnapshotResult:
        read_at = self._clock()
        started = self._monotonic() - self._elapsed_before
        budget = self._overlay.tick_budget_seconds
        deadline = started + budget
        self._read_deadline = deadline
        self._publisher_load = None
        # The publishes after the reads wait until here and no longer: a bus that stalls must not hold the pass to the unit's kill.
        self._publish_deadline = deadline + self._overlay.publish_grace_seconds

        # The advertisement, the lane count and the account reads are independent and each waits on a far command; read at once, a pass
        # takes the longest of them and not their sum (measured: 28 s, 26 s and 6.5 s against the unit's 50 s bound). Each runs
        # on its own thread the pass waits on only until the tick budget's deadline: a read with no answer by then is named slow, never
        # waited on until the unit's run limit kills the pass with nothing written (OMN-23664, 2026-12-13: the open-claims read took
        # about 60 s and 390 fill passes refused on a record that aged out). The failures below are judged in the order the sources
        # were once read in, so a pass with two failures names the same first one.
        ads_read = StepRead(
            "advertisements",
            self._advertisement_source.read_advertisements,
            budget_seconds=budget,
            monotonic=self._monotonic,
        )
        lanes_read = StepRead(
            "open-claims",
            lambda: self._lanes_source.running_lanes(read_at),
            budget_seconds=budget,
            monotonic=self._monotonic,
        )
        rows: tuple[ModelLabHostRow, ...] = ()
        rows_error: PoolSnapshotSourceError | None = None
        try:
            rows = self._host_table_source.read_hosts()
        except PoolSnapshotSourceError as exc:
            rows_error = exc
        accounts_read = (
            StepRead(
                "accounts",
                lambda: self._accounts_source.read_accounts(rows),
                budget_seconds=budget,
                monotonic=self._monotonic,
            )
            if rows_error is None and rows
            else None
        )
        # The publisher's client is loaded beside the far reads, never inside the publish step: the first import of the bus client
        # took 6 to 7 s on a loaded host against a 4 s publish grace, while connect, publish and close took under 0.5 s (OMN-28047).
        if request.write and isinstance(self._publisher, ProtocolPreloadablePublisher):
            self._publisher_load = StepRead(
                "publisher-load",
                self._publisher.preload,
                budget_seconds=budget,
                monotonic=self._monotonic,
            )

        try:
            ads = ads_read.result(deadline)
        except PoolSnapshotSourceError as exc:
            return self._fail(
                request, EnumPoolSnapshotFailureReason.ADVERTISEMENTS_UNREAD, str(exc)
            )

        if rows_error is not None:
            return self._fail(
                request,
                EnumPoolSnapshotFailureReason.HOST_TABLE_UNREAD,
                str(rows_error),
            )

        if not rows or accounts_read is None:
            return self._fail(
                request,
                EnumPoolSnapshotFailureReason.NO_HOSTS,
                "host table is empty",
            )

        lanes_source_name = self._lanes_source.name
        open_claims_read_at: datetime | None = read_at
        open_claims_unread: str | None = None
        slow_step: str | None = None
        lanes: dict[str, int] = {}
        try:
            lanes = lanes_read.result(deadline)
        except (PoolSnapshotReadTimedOutError, PoolSnapshotStepSlowError) as exc:
            # A slow open-claims read, one that timed out on its own limit or one the tick budget ran out on, keeps the last good open
            # claims, the previous record's per-host counts, while the claims' own read time is inside the open-claims bound
            # (OMN-27381). Past the bound, or with none, the snapshot is still written from the parts that were read and its open-claims
            # part is marked unread, with the age of the claims last read, so no reader finds only a stale record (OMN-23664). The
            # bound runs from the claims' read time, which a fallback write carries forward, so the record's own freshness (three
            # ticks) never voids claims that are still good and a hang cannot be carried forever.
            slow_step = f"open-claims: {exc}"
            last_good = self._last_good_lanes(read_at)
            if last_good is not None:
                lanes, open_claims_read_at = last_good
                lanes_source_name = f"{lanes_source_name}(last-good-open-claims)"
                slow_step += (
                    f"; the last good claims, "
                    f"{int((read_at - open_claims_read_at).total_seconds())}s old, stand in"
                )
            else:
                open_claims_read_at = self._open_claims_last_read_at()
                age = (
                    "never read"
                    if open_claims_read_at is None
                    else f"last read {int((read_at - open_claims_read_at).total_seconds())}s ago"
                )
                open_claims_unread = f"{exc} (claims {age})"
                lanes_source_name = OPEN_CLAIMS_UNREAD_PROVENANCE
                slow_step += f"; claims {age}, the hosts' running lanes are unknown"
        except PoolSnapshotSourceError as exc:
            return self._fail(
                request, EnumPoolSnapshotFailureReason.LANES_UNREAD, str(exc)
            )

        try:
            accounts = accounts_read.result(deadline)
        except PoolSnapshotSourceError as exc:
            return self._fail(
                request, EnumPoolSnapshotFailureReason.ACCOUNTS_UNREAD, str(exc)
            )

        snapshot, host_rows = build_pool_snapshot(
            rows, ads, lanes, accounts, self._overlay, read_at, open_claims_unread
        )

        record = ModelPoolSnapshotRecord(
            correlation_id=request.correlation_id,
            read_at=read_at,
            open_claims_read_at=open_claims_read_at,
            max_age_seconds=self._overlay.snapshot_max_age_seconds,
            hosts=host_rows,
            free_slots_total=sum(r.free_slots or 0 for r in host_rows),
            unread_hosts=tuple(r.host for r in host_rows if r.accounts_unread),
            snapshot_path=self._overlay.snapshot_path or "",
            provenance=" + ".join(
                [
                    self._advertisement_source.name,
                    self._host_table_source.name,
                    lanes_source_name,
                    self._accounts_source.name,
                ]
            ),
        )

        if not request.write:
            return ModelPoolSnapshotResult(
                correlation_id=request.correlation_id,
                status=EnumPoolSnapshotStatus.OBSERVED,
                record=record,
            )

        trace(
            f"reads done {self._monotonic() - started:.1f}s after the process start; writing the snapshot"
        )
        try:
            self._store.write(snapshot, record)
        except PoolSnapshotSourceError as exc:
            return self._fail(
                request, EnumPoolSnapshotFailureReason.WRITE_FAILED, str(exc)
            )

        trace(f"snapshot written at {self._monotonic() - started:.1f}s; publishing")
        unpublished = self._publish(self._overlay.snapshot_topic, record)
        if unpublished is not None:
            return self._fail(
                request,
                EnumPoolSnapshotFailureReason.PUBLISH_FAILED,
                f"the snapshot was written but its record was not published: {unpublished}",
            )
        if slow_step is not None:
            # One failure record for the pass, naming the slow step; the snapshot is already written, so this never costs the readers it.
            self._publish_slow_step(request, slow_step, read_at)
        return ModelPoolSnapshotResult(
            correlation_id=request.correlation_id,
            status=EnumPoolSnapshotStatus.WRITTEN,
            record=record,
        )

    def _publish_slow_step(
        self, request: ModelPoolSnapshotRequest, detail: str, read_at: datetime
    ) -> None:
        self._publish(
            self._overlay.failed_topic,
            ModelPoolSnapshotFailedEvent(
                correlation_id=request.correlation_id,
                reason=EnumPoolSnapshotFailureReason.LANES_UNREAD,
                detail=f"the snapshot was written from the parts read; {detail}",
                read_at=read_at,
            ),
        )

    def _last_good_lanes(
        self, read_at: datetime
    ) -> tuple[dict[str, int], datetime] | None:
        """The previous record's running lanes per host and when they were read, while that is inside the open-claims bound, else None."""
        try:
            previous = self._store.read_record()
        except PoolSnapshotSourceError:
            return None
        if previous is None or OPEN_CLAIMS_UNREAD_PROVENANCE in previous.provenance:
            # An unread record carries no counts: its running lanes are zeros by default, never claims that were read.
            return None
        claims_read_at = previous.open_claims_read_at or previous.read_at
        age = (read_at - claims_read_at).total_seconds()
        if age < 0 or age > self._overlay.open_claims_last_good_max_age_seconds:
            return None
        return {row.host: row.running_lanes for row in previous.hosts}, claims_read_at

    def _open_claims_last_read_at(self) -> datetime | None:
        """When the open claims were last read, from the previous record, or None when no record says."""
        try:
            previous = self._store.read_record()
        except PoolSnapshotSourceError:
            return None
        if previous is None:
            return None
        if OPEN_CLAIMS_UNREAD_PROVENANCE in previous.provenance:
            return previous.open_claims_read_at
        return previous.open_claims_read_at or previous.read_at

    def _publish(self, topic: str, event: BaseModel) -> str | None:
        """Publish through the injected transport; the error text when it refuses or does not answer in time, else None."""
        if self._publisher_load is not None:
            # A load that failed or is still running is judged by the publish below, which meets the same error or the same wait.
            with contextlib.suppress(Exception):
                self._publisher_load.result(self._read_deadline)
        read = StepRead(
            "publish",
            lambda: self._publisher.publish(topic, event),
            budget_seconds=self._overlay.publish_grace_seconds,
            monotonic=self._monotonic,
        )
        try:
            read.result(max(self._publish_deadline, self._monotonic() + 0.5))
        except PoolSnapshotStepSlowError as exc:
            return str(exc)
        except Exception as exc:  # the transport's errors are its own types: any refusal is a typed failure here
            return f"{type(exc).__name__}: {exc}"
        return None

    def _fail(
        self,
        request: ModelPoolSnapshotRequest,
        reason: EnumPoolSnapshotFailureReason,
        detail: str,
    ) -> ModelPoolSnapshotResult:
        if request.write:
            unpublished = self._publish(
                self._overlay.failed_topic,
                ModelPoolSnapshotFailedEvent(
                    correlation_id=request.correlation_id,
                    reason=reason,
                    detail=detail,
                    read_at=self._clock(),
                ),
            )
            if unpublished is not None:
                detail = f"{detail} (the failed event was not published: {unpublished})"
        return ModelPoolSnapshotResult(
            correlation_id=request.correlation_id,
            status=EnumPoolSnapshotStatus.FAILED,
            failure_reason=reason,
            failure_detail=detail,
        )


__all__: list[str] = [
    "HandlerPoolSnapshot",
    "build_pool_snapshot",
    "default_overlay",
]
