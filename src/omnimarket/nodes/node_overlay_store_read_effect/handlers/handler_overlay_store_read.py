# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT: read one loaded overlay, keep this host's snapshot, say how the read went.

Placement must work when the store or the broker is down, so readers take the local snapshot and a
refresh keeps it. A refresh that cannot reach the store, or finds nothing or something invalid, leaves
the snapshot as it is. Past an overlay's bound the snapshot reads per that overlay's policy: ``read``
answers and every reading says stale, so a stale table is never silently refused and never silently
trusted; ``refuse`` raises. No usable snapshot reads as unreadable, with its reason.

A host that knows where overlays main stands (``source_head``) does not take "fresh" for an answer while its snapshot's
source is behind it: the refresh asks the store to read through to the record of that revision, and a reading taken
while the snapshot is still behind says which revision it holds and which main has reached (OMN-26432).

An overlay whose policy names a ring host is lab-wide: the ring host takes a new version at once, and every other host
keeps the version it holds until the ring receipt source says the new digest passed a placement probe and a lab-run on
the ring host (OMN-27316). A receipt source that is absent or cannot be read holds the snapshot, so a bad table stops at
the ring host instead of reaching every host. A host with no snapshot at all has nothing to hold and takes the version.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue, ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.age_exempt import (
    loader_unasserted_ids,
    with_declared_age_exemption,
)
from omnimarket.handlers.overlay_store.keep_list import (
    KEEP_LIST_OVERLAY_ID,
    kept_policies,
)
from omnimarket.handlers.overlay_store.kept_set import require_no_cut_over_overlay
from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)
from omnimarket.handlers.overlay_store.store_bus_to_end import (
    OverlayStoreEndNotReachedError,
)
from omnimarket.models.overlay_store import (
    EnumOverlayReadSource,
    EnumOverlayReadState,
    ModelOverlayCompare,
    ModelOverlayDocumentRead,
    ModelOverlayReadPolicy,
    ModelOverlaySnapshotStamp,
    ModelOverlayStoreKeepList,
    ModelOverlayStoreReading,
    ModelOverlayStoreRecord,
)
from omnimarket.nodes.node_overlay_store_read_effect.handlers.source_head import (
    revision_of,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


#: Opens the store error of a reading whose snapshot should have been replaced, or may need to be, and was not.
NOT_REPLACED = "not replaced: "


class OverlayAbsentError(NodeOverlayError):
    """No usable snapshot of the overlay on this host."""


class OverlayStaleError(NodeOverlayError):
    """The overlay's policy refuses a read past its bound."""


class ProtocolOverlayRingReceipts(Protocol):
    """Whether a digest of a lab-wide overlay passed on its ring host."""

    async def passed(self, overlay_id: str, digest: str) -> bool: ...


class ProtocolOverlayReporter(Protocol):
    """Where a reading goes. A reporter that fails never fails the read."""

    async def report(self, reading: ModelOverlayStoreReading) -> None: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


class HandlerOverlayStoreRead:
    """The refresh and the read, with every dependency injected."""

    def __init__(
        self,
        *,
        store: ProtocolOverlayStore,
        snapshot: FileOverlaySnapshot,
        reporter: ProtocolOverlayReporter,
        host: str,
        policies: Mapping[str, ModelOverlayReadPolicy],
        clock: Callable[[], datetime] = _utc_now,
        source_head: Callable[[], str | None] | None = None,
        ring_receipts: ProtocolOverlayRingReceipts | None = None,
        age_exempt: frozenset[str] | None = None,
    ) -> None:
        require_no_cut_over_overlay(policies)
        # Unset, the overlay ids the settings contract declares loader_asserted false (OMN-28011).
        self._age_exempt = loader_unasserted_ids() if age_exempt is None else age_exempt
        self._store = store
        self._snapshot = snapshot
        self._reporter = reporter
        self._host = host
        # ``policies`` is the overlay file's own list; the store's keep-list joins it (OMN-20804).
        self._file_policies = policies
        self._clock = clock
        self._source_head = source_head
        self._ring_receipts = ring_receipts

    @property
    def _policies(self) -> Mapping[str, ModelOverlayReadPolicy]:
        """The file's list with the keep-list this host's snapshot holds, read as it stands now: a refresh that writes the keep-list
        changes it for the rest of the same refresh."""
        return with_declared_age_exemption(
            kept_policies(self._file_policies, self._snapshot), self._age_exempt
        )

    def ring_hosts(self) -> dict[str, str]:
        """The ring host of each overlay whose policy names one."""
        return {
            overlay_id: policy.ring_host
            for overlay_id, policy in self._policies.items()
            if policy.ring_host is not None
        }

    def use_ring_receipts(self, source: ProtocolOverlayRingReceipts | None) -> None:
        """Bind the receipt source once the handler's ring hosts are known."""
        self._ring_receipts = source

    async def handle(self, overlay_id: str) -> ModelOverlayStoreReading:
        """One refresh of one overlay: the store's version into the snapshot, or why it stayed."""
        require_no_cut_over_overlay([overlay_id])
        main = self._source_head() if self._source_head is not None else None
        reading = await self._refresh(overlay_id, main)
        behind = self._behind(overlay_id, main)
        if behind is not None and not reading.detail:
            reading = reading.model_copy(
                update={
                    "detail": f"snapshot holds {behind[0]}, overlays main is at {behind[1]}: "
                    "the store has no record of main yet"
                }
            )
        await self._report(reading)
        return reading

    def _behind(self, overlay_id: str, main: str | None) -> tuple[str, str] | None:
        """``(held, main)`` when overlays main is at a revision the snapshot's source is not; ``None`` otherwise."""
        if main is None:
            return None
        try:
            held = revision_of(self._snapshot.read_stamp(overlay_id).source_ref)
        except OverlaySnapshotError:
            return None
        return None if held == main else (held, main)

    async def _refresh(
        self, overlay_id: str, main: str | None
    ) -> ModelOverlayStoreReading:
        now = self._clock()
        store_error: str | None = None
        held_revision = self._snapshot.read_revision(overlay_id)
        store_revision = 0
        end_not_reached = False
        try:
            through = getattr(self._store, "read_through", None)
            if main is not None and through is not None:
                # Main may be ahead of the snapshot: take the record of main in this tick, not one window per tick.
                record = await through(overlay_id, main)
            else:
                record = await self._store.read_current(overlay_id)
            if record is None:
                # A store that resumes where its last window stopped answers nothing when nothing new was published.
                if not getattr(self._store, "resumes", False):
                    store_error = f"the store holds no overlay {overlay_id}"
            else:
                offered = record.get("revision")
                store_revision = offered if isinstance(offered, int) else 0
                loaded = ModelOverlayStoreRecord.model_validate(record)
                if loaded.overlay_id != overlay_id:
                    raise ValueError(
                        f"asked for {overlay_id}, the store answered {loaded.overlay_id}"
                    )
                if overlay_id == KEEP_LIST_OVERLAY_ID:
                    # A keep-list that names an invalid policy is never written over the one this host holds.
                    ModelOverlayStoreKeepList.model_validate(loaded.document)
                if self._snapshot_is_newer(overlay_id, loaded):
                    # A window that is still catching up delivers old versions first; they never replace a newer snapshot.
                    return self.read(overlay_id)
                held = await self._ring_hold(overlay_id, loaded)
                if held is not None:
                    if store_revision:
                        held = (
                            f"{held}; overlay {overlay_id}: snapshot revision "
                            f"{held_revision or 'unknown'}, store revision {store_revision}"
                        )
                    return self.read(overlay_id).model_copy(update={"detail": held})
                stamp = self._snapshot.write(loaded, written_at=now)
                reading = self._reading(
                    overlay_id, stamp, EnumOverlayReadSource.STORE, None, now=now
                )
                if held_revision and loaded.revision > held_revision:
                    replaced = (
                        f"overlay {overlay_id}: snapshot revision {held_revision} "
                        f"replaced by store revision {loaded.revision}"
                    )
                    reading = reading.model_copy(
                        update={
                            "detail": "; ".join(
                                filter(None, (reading.detail, replaced))
                            )
                        }
                    )
                return reading
        except OverlayStoreEndNotReachedError as exc:
            end_not_reached = True
            store_error = str(exc)
        except ValidationError as exc:
            store_error = f"the store's overlay is invalid: {exc.errors()[0]['msg']}"
        except (
            Exception
        ) as exc:  # any backend failure is one fact: the store did not answer
            store_error = f"{type(exc).__name__}: {exc}"
        if end_not_reached or (
            store_error is not None and store_revision > (held_revision or 0)
        ):
            store_error = (
                f"{NOT_REPLACED}overlay {overlay_id}: snapshot holds revision "
                f"{held_revision or 'unknown'}, store revision {store_revision or 'unread'}: "
                f"{store_error}"
            )
        return self.read(overlay_id, store_error=store_error)

    async def store_record(self, overlay_id: str) -> ModelOverlayStoreRecord | None:
        """The store's newest record of one overlay, read and not mirrored into the snapshot."""
        record = await self._store.read_current(overlay_id)
        if record is None:
            return None
        return ModelOverlayStoreRecord.model_validate(dict(record))

    def loaded_version(self, overlay_id: str) -> tuple[int | None, str]:
        """The revision and document digest of the snapshot this host holds; no store is touched."""
        digest = self._snapshot.read_stamp(overlay_id).digest
        return self._snapshot.read_revision(overlay_id), digest

    async def _ring_hold(
        self, overlay_id: str, loaded: ModelOverlayStoreRecord
    ) -> str | None:
        """Why this host keeps its snapshot of a lab-wide overlay instead of ``loaded``; ``None`` takes it."""
        ring = self._policy(overlay_id).ring_host
        if ring is None or ring == self._host:
            return None
        try:
            held = self._snapshot.read_stamp(overlay_id).digest
        except OverlaySnapshotError:
            return None
        if held == loaded.digest:
            return None
        waiting = f"snapshot held at {held[:12]}: {loaded.digest[:12]} waits for a passing ring receipt from {ring}"
        if self._ring_receipts is None:
            return f"{waiting}; this host has no ring receipt source"
        try:
            if await self._ring_receipts.passed(overlay_id, loaded.digest):
                return None
        except Exception as exc:  # a receipt that cannot be read is no receipt: hold the last good version
            return f"{waiting}; the ring receipt source did not answer: {type(exc).__name__}: {exc}"
        return waiting

    def _snapshot_is_newer(
        self, overlay_id: str, loaded: ModelOverlayStoreRecord
    ) -> bool:
        try:
            held = self._snapshot.read_stamp(overlay_id)
        except OverlaySnapshotError:
            return False
        revision = self._snapshot.read_revision(overlay_id)
        if revision is not None and loaded.revision > revision:
            return False
        return held.loaded_at > loaded.loaded_at

    async def refresh_all(self) -> tuple[ModelOverlayStoreReading, ...]:
        """One refresh of every overlay this host keeps: the store's keep-list first, then each overlay it and the file name.

        The keep-list reading comes last, and only when the store holds a record of it or this host holds a snapshot of one: a store
        with no keep-list yet leaves the file's list as it stands and is no failure."""
        keep_reading = await self._refresh_keep_list()
        kept = self._policies
        require_no_cut_over_overlay(kept)
        readings = [
            await self.handle(overlay_id)
            for overlay_id in kept
            if overlay_id != KEEP_LIST_OVERLAY_ID
        ]
        if keep_reading is not None:
            readings.append(keep_reading)
        return tuple(readings)

    async def _refresh_keep_list(self) -> ModelOverlayStoreReading | None:
        """The store's keep-list into the snapshot, or ``None`` when there is nothing of it to report.

        No revision of the overlay home's main applies to a record only a set writes, so the read asks for the newest and no more. A
        host that holds no snapshot of it reports nothing unless the store's record was refused as invalid: no keep-list yet, or a
        store that did not answer (every kept overlay's own reading says so), leaves the file's list as it stands."""
        reading = await self._refresh(KEEP_LIST_OVERLAY_ID, None)
        refused = "the store's overlay is invalid" in (reading.store_error or "")
        if reading.state is EnumOverlayReadState.UNREADABLE and not refused:
            return None
        await self._report(reading)
        return reading

    def read(
        self, overlay_id: str, *, store_error: str | None = None
    ) -> ModelOverlayStoreReading:
        """The snapshot as it stands, with its age against the bound. Touches no store."""
        now = self._clock()
        try:
            stamp = self._snapshot.read_stamp(overlay_id)
        except OverlaySnapshotError as exc:
            return ModelOverlayStoreReading(
                host=self._host,
                overlay_id=overlay_id,
                state=EnumOverlayReadState.UNREADABLE,
                stale_after_s=self._policy(overlay_id).stale_after_s,
                store_error=store_error,
                detail=str(exc),
                read_at=now,
            )
        return self._reading(
            overlay_id, stamp, EnumOverlayReadSource.SNAPSHOT, store_error, now=now
        )

    def read_document(self, overlay_id: str) -> ModelOverlayDocumentRead:
        """The document with its reading; absent raises, and stale raises where the policy refuses."""
        reading = self.read(overlay_id)
        if reading.state is EnumOverlayReadState.UNREADABLE:
            raise OverlayAbsentError(f"overlay {overlay_id}: {reading.detail}")
        if (
            reading.state is EnumOverlayReadState.STALE
            and self._policy(overlay_id).on_stale == "refuse"
        ):
            raise OverlayStaleError(f"overlay {overlay_id}: {reading.detail}")
        return ModelOverlayDocumentRead(
            document=self._snapshot.read_document(overlay_id), reading=reading
        )

    def _policy(self, overlay_id: str) -> ModelOverlayReadPolicy:
        policy = self._policies.get(overlay_id)
        if policy is None:
            raise NodeOverlayError(
                f"overlay {overlay_id}: this host keeps {sorted(self._policies)}"
            )
        return policy

    def _reading(
        self,
        overlay_id: str,
        stamp: ModelOverlaySnapshotStamp,
        source: EnumOverlayReadSource,
        store_error: str | None,
        *,
        now: datetime,
    ) -> ModelOverlayStoreReading:
        policy = self._policy(overlay_id)
        bound = policy.stale_after_s
        age = (now - stamp.loaded_at).total_seconds()
        stale = age > bound and not policy.age_exempt
        return ModelOverlayStoreReading(
            host=self._host,
            overlay_id=overlay_id,
            state=EnumOverlayReadState.STALE if stale else EnumOverlayReadState.FRESH,
            source=source,
            digest=stamp.digest,
            age_s=round(age, 1),
            stale_after_s=bound,
            store_error=store_error,
            detail=(
                f"source last asserted {age:.0f}s ago, over the {bound}s bound"
                if stale
                else ""
            ),
            read_at=now,
        )

    async def _report(self, reading: ModelOverlayStoreReading) -> None:
        try:
            await self._reporter.report(reading)
        except (
            Exception
        ) as exc:  # the read stands; a lost report is printed, never raised
            sys.stderr.write(
                f"overlay reading not reported: {type(exc).__name__}: {exc}\n"
            )


def _row_key(row: object) -> str | None:
    return (
        str(row["name"])
        if isinstance(row, Mapping) and isinstance(row.get("name"), str)
        else None
    )


def _walk(
    left: JsonValue,
    right: JsonValue,
    path: str,
    differing: list[str],
    counts: list[int],
) -> None:
    counts[0] += 1
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        for key in sorted(set(left) | set(right)):
            where = f"{path}.{key}" if path else key
            if key not in left or key not in right:
                differing.append(where)
            else:
                _walk(left[key], right[key], where, differing, counts)
        return
    if isinstance(left, list) and isinstance(right, list):
        keys_left = [_row_key(item) for item in left]
        keys_right = [_row_key(item) for item in right]
        if all(keys_left) and all(keys_right) and left and right:
            counts[1] += len(left)
            if keys_left != keys_right:
                differing.append(f"{path}.<row order or names>")
            by_name = dict(zip(keys_right, right, strict=True))
            for name, row in zip(keys_left, left, strict=True):
                if name in by_name:
                    _walk(row, by_name[name], f"{path}.{name}", differing, counts)
            return
        if len(left) != len(right):
            differing.append(f"{path}.<length>")
            return
        for index, (one, other) in enumerate(zip(left, right, strict=True)):
            _walk(one, other, f"{path}[{index}]", differing, counts)
        return
    if left != right or type(left) is not type(right):
        differing.append(path)


def compare_documents(
    source: Mapping[str, JsonValue], stored: Mapping[str, JsonValue]
) -> ModelOverlayCompare:
    """Column by column, with a list of named rows compared row by row and by name."""
    differing: list[str] = []
    counts = [0, 0]
    _walk(dict(source), dict(stored), "", differing, counts)
    return ModelOverlayCompare(
        equal=not differing,
        paths_compared=counts[0],
        rows_compared=counts[1],
        differing=tuple(differing),
    )


__all__ = [
    "NOT_REPLACED",
    "HandlerOverlayStoreRead",
    "OverlayAbsentError",
    "OverlayStaleError",
    "ProtocolOverlayReporter",
    "ProtocolOverlayRingReceipts",
    "compare_documents",
]
