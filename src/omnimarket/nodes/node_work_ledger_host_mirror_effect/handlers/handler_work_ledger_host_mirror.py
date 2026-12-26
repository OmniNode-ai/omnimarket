# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerWorkLedgerHostMirror -- a lab host's copy of the rolling work ledger (OMN-25537).

The ledger of record is on the operator host. A lab host's registry clone holds the ledger file as it
stood when the file last went through git, plus the rows the host's own hooks appended since, so on
2026-11-18 the newest canonical row on each of four lab hosts was 35 days old and a ruling written
hours earlier read as absent. The hourly clone fast-forward (the earlier timer) moves tracked files
and cannot carry rows that never reach git.

One tick reads the rows the host has not seen from the work ledger read node over the bus, oldest
first, and appends them to the host's mirror file; the host timer runs it every 120 s. A tick resumes
from a watermark, re-reads ``overlap_seconds`` behind it, and drops a row it already holds by row id.
The mirror's byte length is recorded in the state after each append, so a tick that died between the
append and the state write truncates back to what the state recorded and never leaves a duplicate.
A failed read keeps the pages already recorded and appends nothing more.

A tick that found no watermark has no earlier mirror and may be the only one: the lab fill pod runs it once on an empty
directory and ends its whole pass on a failure (OMN-27381). Such a tick asks a timed-out read again, ``timeout_rereads``
times in all; the ledger reader's replacement leaves it without a ready pod for longer than one read's bound. A tick
that resumes a mirror asks a timed-out read at most once more, and only while ``resume_reread_budget_seconds`` leaves room
for it: leaving it to the next tick put a row 120 s later and past the 300 s bound.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.adapter_bus_read import (
    row_digest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_seed import (
    EnumHostMirrorSeedStatus,
    ModelHostMirrorSeedRequest,
    ModelHostMirrorSeedResult,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_pinned_rulings_mirror import (
    EnumPinnedRulingsStatus,
    ModelPinnedRulingsRequest,
    ModelPinnedRulingsResult,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_work_ledger_host_mirror import (
    MIN_REREAD_SECONDS,
    EnumHostMirrorStatus,
    ModelHostMirrorRequest,
    ModelHostMirrorResult,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadError,
    LedgerReadTimeoutError,
    ModelLedgerRow,
    ProtocolLedgerRowsReader,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
# The stamp a ledger row opens with; its bytes sort as its time does.
_STAMP_BYTES = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")

# A re-ask with less than this left would only be cut off: an answered read takes a few seconds.
_MIN_REREAD_SECONDS = MIN_REREAD_SECONDS


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


class HandlerWorkLedgerHostMirror:
    def __init__(self, reader: ProtocolLedgerRowsReader) -> None:
        self._reader = reader

    def handle(self, request: ModelHostMirrorRequest) -> ModelHostMirrorResult:
        now = request.now or datetime.now(UTC)
        watermark, seen, recorded_bytes = self._load_state(request.state_path)
        reset = False
        mirror = request.mirror_path
        size = mirror.stat().st_size if mirror.exists() else 0
        if watermark is not None and size < recorded_bytes:
            # The mirror lost bytes the state counted: start over from the window rather than trust it.
            watermark, seen, reset = None, {}, True
        if watermark is None:
            recorded_bytes = 0
        since = (
            now - timedelta(seconds=request.window_seconds)
            if watermark is None
            else watermark - timedelta(seconds=request.overlap_seconds)
        )

        appended = 0
        cursor: str | None = None
        record_newest: datetime | None = None
        pages = 0
        partial = False
        detail = ""
        failed = False
        slowest = 0.0
        resumed = watermark is not None
        rereads = 0 if resumed else request.timeout_rereads
        tick_started = time.monotonic()
        # Set for the one re-ask of a resumed tick: what is left of its budget.
        bound: float | None = None
        reread = 0
        page_reads = 0
        while True:
            if pages == request.max_pages:
                partial = True
                break
            started = time.monotonic()
            page_reads += 1
            try:
                if bound is None:
                    page = self._reader.read_rows(
                        since=since, cursor=cursor, page_size=request.page_size
                    )
                else:
                    left, bound = bound, None
                    page = self._reader.read_rows(
                        since=since,
                        cursor=cursor,
                        page_size=request.page_size,
                        timeout_seconds=left,
                    )
            except LedgerReadError as exc:
                slowest = max(slowest, time.monotonic() - started)
                timed_out = isinstance(exc, LedgerReadTimeoutError)
                if timed_out and reread < rereads:
                    reread += 1
                    continue
                if timed_out and resumed and reread == 0:
                    left = request.resume_reread_budget_seconds - (
                        time.monotonic() - tick_started
                    )
                    if left >= _MIN_REREAD_SECONDS:
                        reread, bound = 1, left
                        continue
                failed, detail = True, str(exc)
                if timed_out:
                    detail = (
                        f"rows page {pages + 1} since {since:%Y-%m-%dT%H:%M:%SZ} "
                        f"unanswered after {page_reads} reads: {detail}"
                    )
                break
            slowest = max(slowest, time.monotonic() - started)
            pages += 1
            page_reads = 0
            record_newest = page.record_newest_row_ts or record_newest
            fresh = sorted(
                (
                    row
                    for row in page.rows
                    # A row the snapshot read took as a line alone is held by its digest.
                    if row.row_id not in seen and row_digest(row.raw_row) not in seen
                ),
                key=lambda row: row.row_ts,
            )
            # Each page is appended and recorded before the next is read, so a tick the run limit ends
            # keeps the pages it finished and the next one resumes from them.
            recorded_bytes = self._append(mirror, fresh, recorded_bytes)
            appended += len(fresh)
            if fresh:
                watermark = max(watermark or fresh[-1].row_ts, fresh[-1].row_ts)
                floor = watermark - timedelta(seconds=request.overlap_seconds)
                seen = {rid: ts for rid, ts in seen.items() if ts >= floor}
                seen.update(
                    {row.row_id: row.row_ts for row in fresh if row.row_ts >= floor}
                )
                self._store_state(request.state_path, watermark, seen, recorded_bytes)
            cursor = page.next_cursor
            if cursor is None:
                break

        lag = (
            int((record_newest - watermark).total_seconds())
            if record_newest is not None and watermark is not None
            else None
        )
        if failed:
            status = EnumHostMirrorStatus.REFUSED
        elif partial:
            status = EnumHostMirrorStatus.PARTIAL
        else:
            status = EnumHostMirrorStatus.MIRRORED
        if pages or failed:
            read_note = f"slowest read {slowest:.1f} s"
            if reread:
                read_note = (
                    f"a timed-out read was asked again {reread} time(s); {read_note}"
                )
            detail = f"{detail}; {read_note}" if detail else read_note
        return ModelHostMirrorResult(
            status=status,
            rows_appended=appended,
            pages=pages,
            mirror_path=str(mirror),
            mirror_newest_row_ts=watermark,
            record_newest_row_ts=record_newest,
            lag_seconds=lag,
            reset=reset,
            detail=detail,
        )

    @staticmethod
    def _append(mirror: Path, rows: list[ModelLedgerRow], recorded_bytes: int) -> int:
        mirror.parent.mkdir(parents=True, exist_ok=True)
        with mirror.open("r+b" if mirror.exists() else "wb") as held:
            # Cut back to what the state recorded: bytes past it are an append whose state write never landed.
            held.truncate(recorded_bytes)
            held.seek(recorded_bytes)
            for row in rows:
                held.write(row.raw_row.rstrip("\n").encode("utf-8") + b"\n")
            held.flush()
            os.fsync(held.fileno())
            return held.tell()

    @staticmethod
    def _load_state(path: Path) -> tuple[datetime | None, dict[str, datetime], int]:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            return (
                datetime.fromisoformat(state["watermark"]),
                {rid: datetime.fromisoformat(ts) for rid, ts in state["seen"].items()},
                int(state["mirror_bytes"]),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None, {}, 0

    @staticmethod
    def _store_state(
        path: Path,
        watermark: datetime | None,
        seen: dict[str, datetime],
        mirror_bytes: int,
    ) -> None:
        if watermark is None:
            return
        _atomic_write(
            path,
            json.dumps(
                {
                    "watermark": watermark.isoformat(),
                    "seen": {rid: ts.isoformat() for rid, ts in seen.items()},
                    "mirror_bytes": mirror_bytes,
                }
            ),
        )


class HandlerHostMirrorSeed:
    """A tick with no mirror of its own copies its window from the one a timer on the same machine keeps (OMN-19998).

    The lab fill pod starts empty on every pass and read the whole window from the record each time, 36 to 188 s of a
    590 s pass on 2026-12-24, and a pass ended when that read did. The machine it runs on already holds the same rows:
    its own mirror timer appends them every 120 s. ``handle`` copies the rows stamped inside the window, whole lines
    only, and reads nothing from the bus. A copy whose newest row is older than ``max_age_seconds`` is not written, so
    a stopped timer is never served as the record; the caller then reads the bus as before.
    """

    def handle(self, request: ModelHostMirrorSeedRequest) -> ModelHostMirrorSeedResult:
        now = request.now or datetime.now(UTC)
        floor = now - timedelta(seconds=request.window_seconds)
        cutoff = floor.astimezone(UTC).strftime(_STAMP).encode("ascii")
        kept: list[bytes] = []
        newest = b""
        rows = 0
        keep = False
        try:
            with request.source_path.open("rb") as source:
                for line in source:
                    if not line.endswith(b"\n"):
                        break  # the timer is appending this row now
                    stamp = line[:20]
                    if _STAMP_BYTES.match(stamp):
                        keep = stamp >= cutoff
                        rows += keep
                        newest = max(newest, stamp)
                    # A line with no stamp of its own belongs to the row above it.
                    if keep:
                        kept.append(line)
        except OSError as exc:
            return ModelHostMirrorSeedResult(
                status=EnumHostMirrorSeedStatus.ABSENT,
                detail=f"no mirror to copy at {request.source_path}: {exc.strerror}",
            )
        newest_ts = (
            datetime.strptime(newest.decode("ascii"), _STAMP).replace(tzinfo=UTC)
            if newest
            else None
        )
        age = int((now - newest_ts).total_seconds()) if newest_ts else None
        if age is None or age > request.max_age_seconds or not rows:
            return ModelHostMirrorSeedResult(
                status=EnumHostMirrorSeedStatus.STALE,
                newest_row_ts=newest_ts,
                detail=(
                    f"the mirror at {request.source_path} has its newest row "
                    f"{'never' if age is None else f'{age} s ago'}, over the bound of {request.max_age_seconds} s"
                ),
            )
        request.mirror_path.parent.mkdir(parents=True, exist_ok=True)
        held = request.mirror_path.with_suffix(request.mirror_path.suffix + ".tmp")
        held.write_bytes(b"".join(kept))
        held.replace(request.mirror_path)
        return ModelHostMirrorSeedResult(
            status=EnumHostMirrorSeedStatus.SEEDED,
            rows_written=rows,
            newest_row_ts=newest_ts,
            detail=f"copied from {request.source_path}, newest row {age} s old, no bus read",
        )


class HandlerPinnedRulingsMirror:
    """The rulings a brief cites stay on a host's mirror whatever their age (OMN-26412).

    A lab host's mirror holds the authority rows of the last day and the rulings of the last 30 days, because the bus
    projection answers for recent rows. A brief cites its landing ruling by stamp and lane, and the lane-brief reader
    looks for that row in the file it is given and in the ``archive/`` directory beside it. The standing landing ruling
    is older than 30 days, so a brief built on a lab host stopped at ``lane_brief.py constraints`` exit 3 (read on h202,
    2026-11-22: "no row reads '2026-09-29T06:34:17Z | RULING | lane=orchestrator-83 |'").

    ``handle`` copies each declared ruling, verbatim, from the host's own archive rolls (the registry clone tracks them;
    the projection holds no row that old) into one roll beside the mirror, ``archive/pinned-rulings-split.md``, which the
    brief reader already globs. It rewrites the roll only when its content changes, in stamp order, so two runs write the
    same bytes. A ruling found in no roll is named, not skipped: the caller reports it.
    """

    def handle(self, request: ModelPinnedRulingsRequest) -> ModelPinnedRulingsResult:
        rolls = (
            sorted(request.rolls_directory.glob("*-split.md"))
            if request.rolls_directory.is_dir()
            else []
        )
        found: dict[str, str] = {}
        for roll in rolls:
            with roll.open(encoding="utf-8", errors="replace") as held:
                for line in held:
                    for pin in request.pinned:
                        if pin.prefix not in found and line.startswith(pin.prefix):
                            found[pin.prefix] = line.rstrip("\n")
        missing = tuple(p.prefix for p in request.pinned if p.prefix not in found)
        text = "".join(f"{found[key]}\n" for key in sorted(found))
        target = request.target_path
        if text or target.exists():
            self._write_if_changed(target, text)
        return ModelPinnedRulingsResult(
            status=EnumPinnedRulingsStatus.MISSING
            if missing
            else EnumPinnedRulingsStatus.MIRRORED,
            rows_written=len(found),
            target_path=str(target),
            missing=missing,
            detail=(
                f"no archive roll in {request.rolls_directory} holds: {'; '.join(missing)}"
                if missing
                else ""
            ),
        )

    @staticmethod
    def _write_if_changed(target: Path, text: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_text(encoding="utf-8") == text:
            return
        held = target.with_suffix(target.suffix + ".tmp")
        held.write_text(text, encoding="utf-8")
        held.replace(target)
