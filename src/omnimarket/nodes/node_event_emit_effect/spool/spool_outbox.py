# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""File-based spool outbox for ``node_event_emit_effect`` (OMN-15965 R1).

The hook side appends events to a local spool (fast, never blocks on the
network); the effect node's ``handle()`` drains the spool (publish current +
backlog) opportunistically on invocation. This module owns the on-disk
format and the two-tier bounded policy only -- publish/drain sequencing
lives in ``handlers/handler_event_emit_effect.py``.

Format: one JSON file per pending **(event, fan-out topic)** pair, filename
``{monotonic_seq:020d}{D|T}_{event_id}.json``, sorted lexically for FIFO. The letter is
the tier, so that storing an event opens none of the others (OMN-26620 AC215). An older
onex wrote no letter: such a file is opened once, and its tier is kept in
``older-tiers``. How many there are is kept in ``counted`` (``spool_count.py``), so
storing an event does not list the folder either.
Contents: ``event_id``, ``event_type``, ``topic``, ``tier``, ``payload``,
``partition_key``, ``correlation_id``, ``queued_at`` (UTC, tz-aware).

Cardinality note (OMN-16048): a record is per-TOPIC, not per-event. The
legacy daemon enqueues one ``ModelQueuedEvent`` per fan-out rule, each
carrying that rule's own transformed payload and its own derived partition
key -- two topics of the same event legitimately differ on the wire (e.g.
``prompt.submitted``'s ``strip_prompt`` topic). A single record holding one
shared payload for N topics cannot represent that, so the spool mirrors the
daemon's per-rule shape. Each topic is published and acked independently, so
a partial fan-out failure retries only the topics that actually failed.

Bounded policy (two tiers, per-topic ``tier`` from
``spool/topic_resolver.py``):
    duty_critical: append-only, never drop. On overflow (message-count or
        byte cap), ``append`` raises :class:`SpoolFullError` -- explicit
        backpressure to the caller, no silent loss.
    telemetry: bounded (message-count and byte caps), drop-oldest on
        overflow, with an explicit dropped count returned from ``append()``.

Rights (OMN-28240): a record may hold the text of a task and of its answer. In
the folder onex chooses itself (``owner_only``) the folder is 0700 and every
record 0600 from its first moment. Any other file there, one of an older onex or
a marker of the publish path, is closed to others when the next event is stored.
A folder of another account or a link in its place is refused. A folder that
somebody named is used as it is.

R1 scope note: this spool is tier-aware and functional but not the
formalized, contract-declared durability-tier surface -- that, plus the two
hard backpressure/degrade proof tests, are R2's job (OMN-15966).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from omnimarket.handlers.private_files import (
    close_to_others,
    own_private_folder,
    private_new,
)
from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_count import (
    FolderCount,
    changed_at,
    held_count,
    keep_count,
    read_count,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

logger = logging.getLogger(__name__)

_REASON_SUFFIX = ".reason.json"
_STAGING_SUFFIX = ".quarantining"
_TIER_LETTER = {
    EnumDurabilityTier.DUTY_CRITICAL: "D",
    EnumDurabilityTier.TELEMETRY: "T",
}
_TIER_OF = {letter: tier for tier, letter in _TIER_LETTER.items()}
_RECORD_NAME = re.compile(
    rf"\d{{20}}(?P<tier>[{''.join(_TIER_OF)}]?)_(?P<event_id>.+)\.json"
)
#: The tiers of the records an older onex left, by file name. Not a ``.json`` file:
#: every onex takes those for records.
_OLDER_TIERS = "older-tiers"

JsonType = dict[str, object] | list[object] | str | int | float | bool | None

DEFAULT_MAX_DUTY_CRITICAL_MESSAGES = 100_000
DEFAULT_MAX_DUTY_CRITICAL_BYTES = 268_435_456  # 256 MB
DEFAULT_MAX_TELEMETRY_MESSAGES = 1_000
DEFAULT_MAX_TELEMETRY_BYTES = 10_485_760  # 10 MB


class SpoolFullError(RuntimeError):
    """Raised when a duty_critical event cannot be appended: spool is full.

    Mirrors ``node_emit_daemon``'s ``DurableOutboxFullError`` in shape and
    intent but is declared locally -- ``node_event_emit_effect`` must not
    import ``node_emit_daemon``'s Python modules (see
    ``spool/topic_resolver.py`` module docstring).
    """


@dataclass(frozen=True)
class SpoolRecord:
    """One spooled (event, topic) pair, backed by (at most) one file on disk.

    ``payload`` is the fully enriched, post-transform payload for THIS topic,
    and ``partition_key`` is the key derived from it -- both are computed once
    in the handler and frozen into the record, so a spooled event replays
    byte-identically after a process restart instead of being re-enriched with
    a later clock (OMN-16048).
    """

    event_id: str
    event_type: str
    topic: str
    tier: EnumDurabilityTier
    payload: JsonType
    partition_key: str | None
    correlation_id: str | None
    queued_at: datetime
    content_event_id: str | None = None

    def to_json(self) -> str:
        data: dict[str, object] = {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "topic": self.topic,
            "tier": self.tier.value,
            "payload": self.payload,
            "partition_key": self.partition_key,
            "correlation_id": self.correlation_id,
            "queued_at": self.queued_at.isoformat(),
        }
        if self.content_event_id is not None:
            data["content_event_id"] = self.content_event_id
        return json.dumps(data, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> SpoolRecord:
        data = json.loads(raw)
        if "topic" not in data:
            # Pre-OMN-16048 records carried a ``topics`` list and one shared
            # payload. That format cannot express the per-topic transformed
            # payload / derived partition key the wire contract requires, so
            # it is rejected rather than silently replayed unenriched.
            # ``list_pending`` turns this into a skip-with-warning.
            raise ValueError(
                "spool record has no 'topic' key (pre-OMN-16048 multi-topic "
                "format); it cannot be replayed under the enriched wire "
                "contract"
            )
        queued_at = datetime.fromisoformat(data["queued_at"])
        if queued_at.tzinfo is None:
            queued_at = queued_at.replace(tzinfo=UTC)
        return cls(
            event_id=data["event_id"],
            event_type=data["event_type"],
            topic=data["topic"],
            tier=EnumDurabilityTier(data["tier"]),
            payload=data["payload"],
            partition_key=data.get("partition_key"),
            correlation_id=data.get("correlation_id"),
            queued_at=queued_at,
            content_event_id=data.get("content_event_id"),
        )


@dataclass(frozen=True)
class SpoolFile:
    """A pending spool record with the on-disk path it was loaded from."""

    record: SpoolRecord
    path: Path


@dataclass(frozen=True)
class AppendOutcome:
    """Result of appending one record to the spool.

    ``spool_file`` is ``None`` only when a single telemetry record's
    serialized size alone exceeds ``max_telemetry_bytes`` -- it can never fit
    even after evicting the entire existing backlog, so it is rejected
    outright (counted in ``dropped_count``) rather than written past the
    configured bound.
    """

    spool_file: SpoolFile | None
    dropped_count: int


_last_seq: int = 0


def _next_monotonic_seq() -> int:
    """Nanosecond-resolution monotonic sequence, safe across process restarts.

    Filenames sort lexically for FIFO; a per-process in-memory counter would
    restart at 0 on every new process and sort new events *before* an
    existing on-disk backlog. Wall-clock nanoseconds are monotonic within a
    host and survive restarts; the ``event_id`` filename suffix keeps
    filenames unique even on a same-nanosecond collision.
    """
    global _last_seq
    seq = time.time_ns()
    if seq <= _last_seq:
        seq = _last_seq + 1
    _last_seq = seq
    return seq


class SpoolOutbox:
    """Two-tier file-based spool: never-drop duty_critical, bounded telemetry."""

    def __init__(
        self,
        spool_dir: Path,
        *,
        owner_only: bool = False,
        max_duty_critical_messages: int = DEFAULT_MAX_DUTY_CRITICAL_MESSAGES,
        max_duty_critical_bytes: int = DEFAULT_MAX_DUTY_CRITICAL_BYTES,
        max_telemetry_messages: int = DEFAULT_MAX_TELEMETRY_MESSAGES,
        max_telemetry_bytes: int = DEFAULT_MAX_TELEMETRY_BYTES,
    ) -> None:
        if max_duty_critical_messages < 1:
            raise ValueError("max_duty_critical_messages must be >= 1")
        if max_duty_critical_bytes < 1:
            raise ValueError("max_duty_critical_bytes must be >= 1")
        if max_telemetry_messages < 1:
            raise ValueError("max_telemetry_messages must be >= 1")
        if max_telemetry_bytes < 1:
            raise ValueError("max_telemetry_bytes must be >= 1")
        self._spool_dir = spool_dir
        self._owner_only = owner_only
        self._max_duty_critical_messages = max_duty_critical_messages
        self._max_duty_critical_bytes = max_duty_critical_bytes
        self._max_telemetry_messages = max_telemetry_messages
        self._max_telemetry_bytes = max_telemetry_bytes
        # Fail fast: a spool that cannot create its directory is not safe to
        # operate -- never silently degrade to in-memory-only loss.
        self._make_folder(self._spool_dir)
        if owner_only:
            self._close_to_others()

    def _close_to_others(self) -> None:
        """Close what others can read. While nobody has added a file since the last event
        was stored, only the folders inside can hold one. What lies in quarantine was
        closed before it was moved there."""
        with held_count(self._spool_dir, owner_only=True) as kept:
            count = read_count(kept)
        if count is None or count.changed != changed_at(self._spool_dir):
            close_to_others(self._spool_dir)
            return
        for name in count.folders:
            if name != self.quarantine_dir.name:
                with contextlib.suppress(OSError):
                    close_to_others(self._spool_dir / name)

    def _make_folder(self, folder: Path) -> None:
        if self._owner_only:
            own_private_folder(folder)
        else:
            folder.mkdir(parents=True, exist_ok=True)

    def _new_file(self, path: Path) -> IO[str]:
        if self._owner_only:
            return private_new(path)
        return path.open("w", encoding="utf-8")

    @property
    def spool_dir(self) -> Path:
        return self._spool_dir

    def _pending_paths(self) -> list[Path]:
        return sorted(self._spool_dir.glob("*.json"))

    def _tier_paths(self, tier: EnumDurabilityTier) -> list[Path]:
        result: list[Path] = []
        older: list[Path] = []
        for path in self._pending_paths():
            name = _RECORD_NAME.fullmatch(path.name)
            letter = name["tier"] if name is not None else ""
            if not letter:
                older.append(path)
            elif _TIER_OF[letter] is tier:
                result.append(path)
        if older:
            tiers = self._tiers_of_older(older)
            result.extend(p for p in older if tiers.get(p.name) == tier.value)
            result.sort()
        return result

    def _tiers_of_older(self, older: list[Path]) -> dict[str, str]:
        """The tier of each record an older onex left; each is opened once."""
        kept = self._spool_dir / _OLDER_TIERS
        known: dict[str, str] = {}
        with contextlib.suppress(OSError, ValueError):
            read = json.loads(kept.read_text(encoding="utf-8"))
            known = read if isinstance(read, dict) else {}
        there = {path.name: known.get(path.name) for path in older}
        unread = [path for path in older if there[path.name] is None]
        for path in unread:
            # One that cannot be read counts for no tier, as before.
            there[path.name] = ""
            with contextlib.suppress(OSError, ValueError):
                there[path.name] = self.read(path).tier.value
        tiers = {name: str(tier) for name, tier in there.items()}
        if unread:
            # What is not kept is only read again next time.
            with contextlib.suppress(OSError):
                self._replace(kept, json.dumps(tiers))
        return tiers

    def _replace(self, path: Path, text: str, count: FolderCount | None = None) -> None:
        """Write ``path`` beside its place and move it there in one step. Between its own
        two changes of the folder it looks whether somebody else has changed it: writing
        to the disk takes a while, and an older onex does not wait."""
        count = count or FolderCount()
        tmp_path = path.with_suffix(f".tmp-{os.getpid()}-{_next_monotonic_seq()}")
        try:
            self._still(count)
            with self._new_file(tmp_path) as stream:
                self._changed_here(count)
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            self._still(count)
            os.replace(tmp_path, path)
            self._changed_here(count)
        finally:
            tmp_path.unlink(missing_ok=True)

    def pending_count(self) -> int:
        return len(self._pending_paths())

    @staticmethod
    def _size_of(path: Path) -> int:
        """A pending file's size, or 0 when a concurrent emitter already took it.

        Several emitters share one spool directory, and each drains the backlog, so a
        file listed a moment ago can be acked, evicted or quarantined by a peer before
        it is measured. A file that is gone owes the byte cap nothing.
        """
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    def read(self, path: Path) -> SpoolRecord:
        return SpoolRecord.from_json(path.read_text(encoding="utf-8"))

    def list_pending(self) -> list[SpoolFile]:
        """All pending records, FIFO (oldest first) by filename."""
        files: list[SpoolFile] = []
        for path in self._pending_paths():
            try:
                files.append(SpoolFile(record=self.read(path), path=path))
            except (OSError, ValueError) as exc:
                # Corrupt/truncated file, or a pre-OMN-16048 multi-topic
                # record (see SpoolRecord.from_json). Logged rather than
                # silently skipped so an accumulating unreplayable backlog is
                # visible instead of invisible.
                logger.warning("Skipping unreadable spool record %s: %s", path, exc)
                continue
        return files

    def append(self, record: SpoolRecord) -> AppendOutcome:
        if record.tier is EnumDurabilityTier.DUTY_CRITICAL:
            return self._append_duty_critical(record)
        return self._append_telemetry(record)

    def _write(self, record: SpoolRecord, count: FolderCount) -> Path:
        """Write one spool file atomically: temp file + ``os.replace``.

        An in-place ``write_text`` lets a concurrent reader observe a
        partially written file, or a crash mid-write leave a truncated file
        on disk permanently (``read()``/``list_pending()`` would then swallow
        it as a corrupt record forever). ``os.replace`` is atomic on the same
        filesystem, so readers only ever see the file fully absent or fully
        present.
        """
        place = f"{_next_monotonic_seq():020d}{_TIER_LETTER[record.tier]}"
        path = self._spool_dir / f"{place}_{record.event_id}.json"
        self._replace(path, record.to_json(), count)
        directory = os.open(self._spool_dir, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return path

    def _counted(self) -> FolderCount:
        """What lies in the folder, counted now."""
        changed = changed_at(self._spool_dir)
        results = [
            self._size_of(path)
            for path in self._tier_paths(EnumDurabilityTier.DUTY_CRITICAL)
        ]
        with os.scandir(self._spool_dir) as entries:
            folders = [entry.name for entry in entries if entry.is_dir()]
        return FolderCount(
            changed=changed,
            results=len(results),
            result_bytes=sum(results),
            progress=[
                (path.name, self._size_of(path))
                for path in self._tier_paths(EnumDurabilityTier.TELEMETRY)
            ],
            folders=folders,
        )

    def _count(self, kept: IO[bytes] | None) -> FolderCount:
        """What lies in the folder: as it was kept, or counted when it has changed."""
        count = read_count(kept)
        if count is None or count.changed != changed_at(self._spool_dir):
            return self._counted()
        return count

    def _write_and_keep(
        self, record: SpoolRecord, kept: IO[bytes] | None, count: FolderCount
    ) -> Path:
        """Store the event and count it. ``count.changed`` is 0 when somebody else has
        changed the folder meanwhile: then the next one counts again."""
        path = self._write(record, count)
        size = self._size_of(path)
        if record.tier is EnumDurabilityTier.DUTY_CRITICAL:
            count.results += 1
            count.result_bytes += size
        else:
            count.progress.append((path.name, size))
        keep_count(kept, count)
        return path

    def _still(self, count: FolderCount) -> None:
        """Before the folder is changed here: has somebody else changed it?"""
        if count.changed != changed_at(self._spool_dir):
            count.changed = 0

    def _changed_here(self, count: FolderCount) -> None:
        """The folder was changed here, and the count is right for it as it is now."""
        if count.changed:
            count.changed = changed_at(self._spool_dir)

    def _move(self, path: Path, to: Path) -> None:
        """Move an event into the folder or out of it, while no other program counts. The
        next one that is stored counts again."""
        with held_count(self._spool_dir, owner_only=self._owner_only):
            os.replace(path, to)

    def _append_duty_critical(self, record: SpoolRecord) -> AppendOutcome:
        body_bytes = len(record.to_json().encode("utf-8"))
        with held_count(self._spool_dir, owner_only=self._owner_only) as kept:
            count = self._count(kept)
            if self._too_many(count, body_bytes):
                count = self._counted()  # nothing is refused on a count that was kept
            if count.results >= self._max_duty_critical_messages:
                raise SpoolFullError(
                    f"Duty-critical spool full: {count.results}/"
                    f"{self._max_duty_critical_messages} pending; refusing to "
                    f"drop event {record.event_id}"
                )
            if self._too_many(count, body_bytes):
                raise SpoolFullError(
                    f"Duty-critical spool byte cap reached: "
                    f"{count.result_bytes}+{body_bytes} > "
                    f"{self._max_duty_critical_bytes}; refusing to drop event "
                    f"{record.event_id}"
                )
            path = self._write_and_keep(record, kept, count)
        return AppendOutcome(
            spool_file=SpoolFile(record=record, path=path), dropped_count=0
        )

    def _too_many(self, count: FolderCount, body_bytes: int) -> bool:
        return (
            count.results >= self._max_duty_critical_messages
            or count.result_bytes + body_bytes > self._max_duty_critical_bytes
        )

    def _append_telemetry(self, record: SpoolRecord) -> AppendOutcome:
        body_bytes = len(record.to_json().encode("utf-8"))

        # A single record whose own serialized size exceeds the byte cap can
        # never fit -- not even after evicting the entire existing backlog.
        # Reject it outright instead of evicting everything and writing past
        # the configured bound anyway.
        if body_bytes > self._max_telemetry_bytes:
            logger.warning(
                "Dropping oversized telemetry event %s: %d bytes > "
                "max_telemetry_bytes=%d",
                record.event_id,
                body_bytes,
                self._max_telemetry_bytes,
            )
            return AppendOutcome(spool_file=None, dropped_count=1)

        dropped = 0
        with held_count(self._spool_dir, owner_only=self._owner_only) as kept:
            count = self._count(kept)
            self._still(count)
            existing_bytes = count.progress_bytes
            while count.progress and (
                len(count.progress) >= self._max_telemetry_messages
                or existing_bytes + body_bytes > self._max_telemetry_bytes
            ):
                oldest, size = count.progress.pop(0)
                existing_bytes -= size
                with contextlib.suppress(OSError):
                    (self._spool_dir / oldest).unlink()
                    dropped += 1
            self._changed_here(count)
            path = self._write_and_keep(record, kept, count)
        return AppendOutcome(
            spool_file=SpoolFile(record=record, path=path), dropped_count=dropped
        )

    @property
    def quarantine_dir(self) -> Path:
        """Where records the broker will never accept are moved to.

        A SUBDIRECTORY of the spool rather than a sibling, for two reasons that
        are both correctness rather than taste. It is guaranteed to be on the
        same filesystem, so the move is an atomic ``os.replace`` and a record
        can never exist in neither place or both. And ``_pending_paths`` globs
        ``*.json`` non-recursively, so a quarantined record leaves the pending
        queue by the act of being moved -- there is no second list to keep in
        agreement with the first.
        """
        return self._spool_dir / "quarantine"

    def quarantine(self, path: Path, reason: ModelQuarantineReason) -> Path:
        """Move one record out of the pending queue, with its reason beside it.

        A MOVE, never a delete. The record is unpublishable against today's
        broker state, which is a statement about a grant, not about the
        record: the grant can be provisioned and the record replayed. Deleting
        it would make a missing authorization indistinguishable from data that
        never existed.

        The record and its reason change as one transition, and only the
        caller that owns the record writes a reason (OMN-27776). Ownership is
        taken first, by an atomic rename of the pending file into a staging
        name inside the quarantine directory; a caller whose source is already
        gone lost the race to a peer, returns without touching the peer's
        reason, and writes nothing. The winner then publishes the reason and
        renames the staged record to its final name, so a record is never
        visible in quarantine without the reason that names it. If the reason
        cannot be written the record goes back to pending.
        """
        self._make_folder(self.quarantine_dir)
        destination = self.quarantine_dir / path.name
        staging = self.quarantine_dir / f"{path.name}{_STAGING_SUFFIX}"
        try:
            self._move(path, staging)
        except FileNotFoundError:
            # A peer emitter drained the same record first (it published and acked it,
            # or quarantined it with its own reason). The record has left the pending
            # queue either way, which is all this call owes. The peer's reason, if any,
            # is not ours to rewrite.
            logger.info(
                "Spool record %s left the pending queue before this quarantine",
                path.name,
            )
            return destination
        reason_path = self.quarantine_dir / f"{path.stem}{_REASON_SUFFIX}"
        tmp_reason = reason_path.with_suffix(
            f".tmp-{os.getpid()}-{_next_monotonic_seq()}"
        )
        try:
            with self._new_file(tmp_reason) as stream:
                stream.write(reason.model_dump_json(indent=2))
            os.replace(tmp_reason, reason_path)
            os.replace(staging, destination)
        except BaseException:
            tmp_reason.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                self._move(staging, path)
            raise
        logger.warning(
            "Quarantined spool record %s: %s (topic %s, event %s). It is moved, "
            "not deleted -- provision the grant and replay it.",
            path.name,
            reason.reason_code,
            reason.topic,
            reason.event_id,
        )
        return destination

    def _record_path_for(self, reason_path: Path) -> Path | None:
        """The record a reason file names: its terminal ``.reason.json`` swapped for ``.json``.

        Only the terminal suffix is removed. An event id that itself contains
        ``.reason`` keeps it (OMN-27776).
        """
        name = reason_path.name
        if not name.endswith(_REASON_SUFFIX) or name == _REASON_SUFFIX:
            return None
        return self.quarantine_dir / f"{name.removesuffix(_REASON_SUFFIX)}.json"

    def _matched_pair(
        self, reason_path: Path
    ) -> tuple[Path, ModelQuarantineReason] | None:
        """The quarantined record and reason of one sidecar, or None unless they agree.

        The sidecar must be a regular file that parses strictly as a
        :class:`ModelQuarantineReason` (unknown fields refused). The record it
        names must be a regular file, parse as a spool record, carry a
        ``{seq:020d}{D|T}_{event_id}.json`` filename (an older one has no letter),
        and match the sidecar on event id, event type, topic and queue time. Anything short of that selects
        nothing (OMN-27776).
        """
        record_path = self._record_path_for(reason_path)
        if record_path is None:
            return None
        try:
            if reason_path.is_symlink() or record_path.is_symlink():
                return None
            reason = ModelQuarantineReason.model_validate_json(
                reason_path.read_text(encoding="utf-8")
            )
            record = self.read(record_path)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if reason.schema_version != 1:
            return None
        name = _RECORD_NAME.fullmatch(record_path.name)
        if name is None or name["event_id"] != reason.event_id:
            return None
        if (
            record.event_id != reason.event_id
            or record.event_type != reason.event_type
            or record.topic != reason.topic
            or record.queued_at != reason.queued_at
        ):
            return None
        return record_path, reason

    def quarantined_count_for(self, reason_code: str) -> int:
        """How many quarantined records carry this ``reason_code``."""
        if not self.quarantine_dir.is_dir():
            return 0
        count = 0
        for reason_path in self.quarantine_dir.glob(f"*{_REASON_SUFFIX}"):
            matched = self._matched_pair(reason_path)
            if matched is not None and matched[1].reason_code == reason_code:
                count += 1
        return count

    def requeue_quarantined(self, reason_code: str, *, fits_within_bytes: int) -> int:
        """Move quarantined records of one class back to pending; return how many.

        A size refusal is a verdict about the producer's limit at the time, not
        about the record (OMN-27212): when the limit is raised the record is
        owed again. A record is requeued only when its sidecar names it with a
        full identity match (see :meth:`_matched_pair`) and its file size, which
        is at least its payload size, is within ``fits_within_bytes``, so a
        limit that is still too small leaves it quarantined rather than cycling
        it. The move is an atomic ``os.replace`` and the reason file is removed
        after it, so a crash leaves an inert orphan reason, never a lost record.
        """
        if not self.quarantine_dir.is_dir():
            return 0
        requeued = 0
        for reason_path in sorted(self.quarantine_dir.glob(f"*{_REASON_SUFFIX}")):
            matched = self._matched_pair(reason_path)
            if matched is None:
                continue
            record_path, reason = matched
            if reason.reason_code != reason_code:
                continue
            try:
                if record_path.stat().st_size > fits_within_bytes:
                    continue
                self._move(record_path, self._spool_dir / record_path.name)
            except FileNotFoundError:
                continue
            with contextlib.suppress(FileNotFoundError):
                reason_path.unlink()
            requeued += 1
        return requeued

    def quarantined_count(self) -> int:
        """How many records are currently quarantined. Zero when none ever were."""
        if not self.quarantine_dir.is_dir():
            return 0
        return len(
            [
                p
                for p in self.quarantine_dir.glob("*.json")
                if not p.name.endswith(".reason.json")
            ]
        )

    def ack(self, path: Path) -> None:
        """Delete a spooled file after a confirmed publish. Idempotent."""
        name = _RECORD_NAME.fullmatch(path.name)
        with held_count(self._spool_dir, owner_only=self._owner_only) as kept:
            count = read_count(kept)
            right = count is not None and count.changed == changed_at(self._spool_dir)
            size = self._size_of(path)
            try:
                path.unlink()
            except FileNotFoundError:
                return
            if count is None or not right or name is None or not name["tier"]:
                return  # the next event that is stored counts again
            tier = _TIER_OF[name["tier"]]
            count.take(
                path.name, result=tier is EnumDurabilityTier.DUTY_CRITICAL, size=size
            )
            count.changed = changed_at(self._spool_dir)
            keep_count(kept, count)


__all__: list[str] = [
    "DEFAULT_MAX_DUTY_CRITICAL_BYTES",
    "DEFAULT_MAX_DUTY_CRITICAL_MESSAGES",
    "DEFAULT_MAX_TELEMETRY_BYTES",
    "DEFAULT_MAX_TELEMETRY_MESSAGES",
    "AppendOutcome",
    "JsonType",
    "ModelQuarantineReason",
    "SpoolFile",
    "SpoolFullError",
    "SpoolOutbox",
    "SpoolRecord",
]
