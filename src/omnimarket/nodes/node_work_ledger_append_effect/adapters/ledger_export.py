# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger file as a read-only export of the database (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: once the serve writes to the database alone, the file is generated from the
database so the readers that still open it keep working, until nothing opens it and it is deleted.

ONE WRITER. Each pass takes the file judge's own lock (``.ledger_locks/<name>.<digest>.flock`` beside the
resolved file, the lock every writer and the roll take), reads the watermark under it, appends the rows
above the watermark in ``ledger_seq`` order to the file's current text, writes the result beside it, sets
mode 0400 and renames it over the resolved file (never over a symlink to it), then records the new
watermark. The file judge's own append opens the file for writing and is refused by the mode.

THE ROLL. The exporter also moves the oldest rows to the day's archive split beside the file, in the split's
existing shape, before the file judge's roll would (its caps are 4,000 rows or 4 MB), so that roll finds
nothing over its caps and the exporter stays the one writer.

THE WATERMARK. The highest ``ledger_seq`` the file holds, kept beside the file. It is written at the flip
(the database's head once every row of the file is in it) and never guessed: a pass with no watermark
refuses. Its presence is what makes the database the authority on this host: the serve resumes on the
database while it exists, and a rollback removes it last. A row is exported once: a pass that died between
the file and the watermark is repeated without writing a row twice.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import asyncpg
import click

LOCK_DIRNAME = ".ledger_locks"
LOCK_SUFFIX = ".flock"
WATERMARK_SUFFIX = ".export-seq"
# Beside the watermark: the path of the KEY=VALUE file that names the database, never its value.
DB_RECORD_SUFFIX = ".export-db"
EXPORT_MODE = 0o400
# Owner and group only: the ledger holds operator rows, so it is never world-readable.
WRITABLE_MODE = 0o640
PAGE_ROWS = 5000
ROLL_MAX_ROWS = 3000
ROLL_MAX_BYTES = 3_000_000
ROLL_KEEP_ROWS = 2000
ARCHIVE_DIRNAME = "archive"
SEQ_CACHE_SUFFIX = ".ledger_seq.json"
SEQ_TAIL_BYTES = 256
_SECTION_HEADING = re.compile(r"^## .*Action Log \(append-only\)\s*$", re.MULTILINE)
_ROW_START = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| [^|\r\n]+(?:\||$)", re.MULTILINE
)
# The pointer lines a roll writes under the section heading; each roll replaces them.
_POINTER_MARKS = ("<!-- ledger-roll:", "> Older rows live in")


class ExportWatermarkMissingError(RuntimeError):
    """No watermark: the exporter does not know which rows the file holds."""


class ProtocolExportRows(Protocol):
    def rows_after(self, seq: int, limit: int) -> list[tuple[int, str]]:
        """Rows with a ``ledger_seq`` above ``seq``, in sequence order, at most ``limit``."""
        ...

    def head(self) -> int:
        """The highest ``ledger_seq`` in the database."""
        ...


def ledger_lock_path(ledger: Path) -> Path:
    """The one lock file every writer of ``ledger`` takes: a function of the resolved path only."""
    resolved = ledger.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:24]
    return resolved.parent / LOCK_DIRNAME / f"{resolved.name}.{digest}{LOCK_SUFFIX}"


def export_watermark_path(ledger: Path) -> Path:
    target = ledger.resolve()
    return target.with_name(target.name + WATERMARK_SUFFIX)


def seq_cache_path(ledger: Path) -> Path:
    """The file judge's sequence cache: the last ``ledger_seq`` it gave and where the file ended then."""
    return ledger_lock_path(ledger).with_suffix(SEQ_CACHE_SUFFIX)


def read_seq_cache(ledger: Path) -> tuple[int, int] | None:
    """The last sequence the file judge gave and the file's size then, or None when it numbers nothing."""
    try:
        raw = json.loads(seq_cache_path(ledger).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return int(raw["ledger_seq"]), int(raw["offset"])


def _split_rows(text: str) -> tuple[str, list[str]]:
    """The text before the first row of the action log, and each row with its continuation lines."""
    heading = _SECTION_HEADING.search(text)
    starts = [
        m.start() for m in _ROW_START.finditer(text, heading.end() if heading else 0)
    ]
    if not starts:
        return text, []
    ends = [*starts[1:], len(text)]
    return text[: starts[0]], [text[a:b] for a, b in zip(starts, ends, strict=True)]


def export_db_record_path(ledger: Path) -> Path:
    target = ledger.resolve()
    return target.with_name(target.name + DB_RECORD_SUFFIX)


def recorded_db_env_file(ledger: Path) -> str:
    """The env file the handover recorded for this ledger's database, or empty."""
    try:
        return export_db_record_path(ledger).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def read_export_watermark(ledger: Path) -> int | None:
    try:
        return int(export_watermark_path(ledger).read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return None


def write_export_watermark(ledger: Path, seq: int) -> None:
    _write_atomic(export_watermark_path(ledger), f"{seq}\n", 0o600)


class PostgresExportRows:
    """The rows of ``work_ledger_rows`` by sequence."""

    def __init__(
        self,
        dsn: str,
        *,
        ledger_id: str = "rolling-work-ledger",
        schema: str = "omninode_internal",
        connect: Callable[[str], Awaitable[asyncpg.Connection]] = asyncpg.connect,
    ) -> None:
        self._dsn = dsn
        self._connect = connect
        self._ledger_id = ledger_id
        self._rows = f"{schema}.work_ledger_rows"

    async def _fetch(self, sql: str, *args: object) -> list[asyncpg.Record]:
        conn = await self._connect(self._dsn)
        try:
            return list(await conn.fetch(sql, *args))
        finally:
            await conn.close()

    def rows_after(self, seq: int, limit: int) -> list[tuple[int, str]]:
        records = asyncio.run(
            self._fetch(
                f"SELECT ledger_seq, raw_row FROM {self._rows} WHERE ledger_id = $1 "
                "AND ledger_seq > $2 ORDER BY ledger_seq LIMIT $3",
                self._ledger_id,
                seq,
                limit,
            )
        )
        return [(int(r["ledger_seq"]), str(r["raw_row"])) for r in records]

    def head(self) -> int:
        records = asyncio.run(
            self._fetch(
                f"SELECT coalesce(max(ledger_seq), 0) AS head FROM {self._rows} WHERE ledger_id = $1",
                self._ledger_id,
            )
        )
        return int(records[0]["head"])


class LedgerExporter:
    def __init__(
        self,
        rows: ProtocolExportRows,
        ledger: Path,
        *,
        lock_wait_s: float = 30.0,
        roll_max_rows: int = ROLL_MAX_ROWS,
        roll_max_bytes: int = ROLL_MAX_BYTES,
        roll_keep_rows: int = ROLL_KEEP_ROWS,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not 0 < roll_keep_rows < roll_max_rows:
            raise ValueError("a roll keeps at least one row and fewer than its cap")
        self._rows = rows
        self._ledger = ledger
        self._lock_wait_s = lock_wait_s
        self._roll_max_rows = roll_max_rows
        self._roll_max_bytes = roll_max_bytes
        self._roll_keep_rows = roll_keep_rows
        self._now = now

    @property
    def target(self) -> Path:
        return self._ledger.resolve()

    @property
    def watermark_path(self) -> Path:
        return export_watermark_path(self._ledger)

    def watermark(self) -> int | None:
        return read_export_watermark(self._ledger)

    def init_watermark(self, seq: int) -> None:
        write_export_watermark(self._ledger, seq)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[bool]:
        lock = ledger_lock_path(self._ledger)
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + self._lock_wait_s
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        yield False
                        return
                    time.sleep(0.05)
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def export_once(self) -> int:
        """Append the rows above the watermark; returns how many, 0 when none or the lock was busy."""
        if self.watermark() is None:
            raise ExportWatermarkMissingError(
                f"no export watermark at {self.watermark_path}: it is written at the flip, never guessed"
            )
        with self._locked() as held:
            return self._append_page(EXPORT_MODE) if held else 0

    def take_over(self, fence_seq: int, *, db_env_file: str = "") -> None:
        """Make the database the authority on disk: the file read-only, then the watermark at ``fence_seq``.

        ``db_env_file``, the path the serve read the database's address from, is recorded beside the file:
        a unit rendered again without it would leave a serve that can take no row (the host's drift fix
        rendered the ledger host's unit again on 2026-12-14).
        The caller holds the serve's fence and has checked that the file's last row is the row at
        ``fence_seq``. The watermark goes last, because its presence is the authority."""
        with self._locked() as held:
            if not held:
                raise TimeoutError(
                    f"the ledger lock was busy for {self._lock_wait_s:g}s"
                )
            os.chmod(self.target, EXPORT_MODE)
            if db_env_file:
                _write_atomic(
                    export_db_record_path(self._ledger), f"{db_env_file}\n", 0o600
                )
            self.init_watermark(fence_seq)

    def hand_back(self) -> int:
        """Make the file the authority again; returns how many rows this wrote.

        Under the file judge's lock: every row of the database above the watermark is written, the judge's
        sequence cache is set to the last of them so it numbers the next row after it, the file is
        writable again, and the watermark goes last, because its absence is the authority."""
        with self._locked() as held:
            if not held:
                raise TimeoutError(
                    f"the ledger lock was busy for {self._lock_wait_s:g}s"
                )
            written = 0
            while page := self._append_page(WRITABLE_MODE):
                written += page
            mark = self.watermark()
            head = self._rows.head()
            if mark != head:
                raise RuntimeError(
                    f"the file holds rows through {mark}, the database through {head}"
                )
            self._write_seq_cache(head)
            os.chmod(self.target, WRITABLE_MODE)
            self.watermark_path.unlink()
            export_db_record_path(self._ledger).unlink(missing_ok=True)
            return written

    def _append_page(self, mode: int) -> int:
        """One page of rows, the caller holding the lock. Never writes a row the file already holds."""
        mark = self.watermark()  # read under the lock: a rollback may have removed it
        if mark is None:
            return 0
        rows = self._rows.rows_after(mark, PAGE_ROWS)
        if not rows:
            return 0
        target = self.target
        text = target.read_text(encoding="utf-8")
        if text and not text.endswith("\n"):
            text += "\n"
        present = {row.strip() for row in _split_rows(text)[1]}
        text += "".join(
            raw.rstrip("\n") + "\n" for _, raw in rows if raw.strip() not in present
        )
        _write_atomic(target, self._rolled(text), mode)
        self.init_watermark(rows[-1][0])
        return len(rows)

    def _rolled(self, text: str) -> str:
        """``text`` with its oldest rows moved to the day's archive split once it is over a cap."""
        head, rows = _split_rows(text)
        size = len(text.encode("utf-8"))
        if len(rows) <= self._roll_keep_rows or (
            len(rows) <= self._roll_max_rows and size <= self._roll_max_bytes
        ):
            return text
        moved, kept = rows[: -self._roll_keep_rows], rows[-self._roll_keep_rows :]
        target = self.target
        stamp = self._now().strftime("%Y-%m-%dT%H:%M:%SZ")
        archive = (
            target.parent / ARCHIVE_DIRNAME / f"{target.stem}_{stamp[:10]}-split.md"
        )
        before = archive.read_text(encoding="utf-8") if archive.exists() else ""
        # A pass that died after the archive and before the file moves the same rows again: once is enough.
        archived = {row.strip() for row in _split_rows(before)[1]}
        fresh = [row for row in moved if row.strip() not in archived]
        if fresh:
            meta = json.dumps(
                {
                    "source": target.name,
                    "rolled_at": stamp,
                    "entries": len(fresh),
                    "writer": "work-ledger export",
                },
                sort_keys=True,
            )
            archive.parent.mkdir(parents=True, exist_ok=True)
            gap = "" if not before else ("\n" if before.endswith("\n") else "\n\n")
            _write_atomic(
                archive,
                f"{before}{gap}<!-- ledger-roll-archive {meta} -->\n"
                f"## Rolled from {target.name} at {stamp} -- {len(fresh)} rows\n\n"
                + "".join(row.rstrip("\n") + "\n" for row in fresh),
                WRITABLE_MODE,
            )
        preamble = "".join(
            line
            for line in head.splitlines(keepends=True)
            if not line.startswith(_POINTER_MARKS)
        ).rstrip("\n")
        reference = f"{ARCHIVE_DIRNAME}/{archive.name}"
        pointer = json.dumps(
            {"archive": reference, "entries_rolled": len(moved), "rolled_at": stamp},
            sort_keys=True,
        )
        return (
            f"{preamble}\n\n{_POINTER_MARKS[0]} {pointer} -->\n"
            f"{_POINTER_MARKS[1]} `{reference}` -- {len(moved)} rows rolled at {stamp}.\n\n"
            + "".join(kept)
        )

    def _write_seq_cache(self, seq: int) -> None:
        data = self.target.read_bytes()
        body = {
            "ledger_seq": seq,
            "offset": len(data),
            "tail": hashlib.sha256(data[-SEQ_TAIL_BYTES:]).hexdigest(),
            "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _write_atomic(
            seq_cache_path(self._ledger), json.dumps(body, sort_keys=True) + "\n", 0o600
        )


def _write_atomic(path: Path, text: str, mode: int) -> None:
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
        raise


__all__: list[str] = [
    "EXPORT_MODE",
    "ExportWatermarkMissingError",
    "LedgerExporter",
    "PostgresExportRows",
    "ProtocolExportRows",
    "export_db_record_path",
    "export_watermark_path",
    "ledger_lock_path",
    "read_export_watermark",
    "read_seq_cache",
    "recorded_db_env_file",
    "write_export_watermark",
]


@click.command("export")
@click.option(
    "--ledger",
    type=click.Path(dir_okay=False, path_type=Path),
    required=True,
    help="The ledger file the database is exported to (read-only, this command its one writer).",
)
@click.option(
    "--interval-s",
    type=click.FloatRange(min=0.5),
    default=5.0,
    show_default=True,
)
@click.option("--once", is_flag=True, help="Export one pass and exit.")
def export_command(ledger: Path, interval_s: float, once: bool) -> None:
    """Keep the ledger file a read-only export of work_ledger_rows (OMN-19609).

    The watermark is written by the serve's handover; with none this exits 78 and exports nothing."""
    from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
        WorkLedgerDbConfigError,
        resolve_db_url,
    )

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    log = logging.getLogger("omnimarket.work_ledger_export")
    try:
        exporter = LedgerExporter(
            PostgresExportRows(resolve_db_url(ledger=ledger)), ledger
        )
    except WorkLedgerDbConfigError as exc:
        click.echo(f"export: {exc}", err=True)
        sys.exit(78)
    while True:
        try:
            count = exporter.export_once()
        except ExportWatermarkMissingError as exc:
            click.echo(f"export: {exc}", err=True)
            sys.exit(78)
        except Exception:  # a database fault is retried on the next pass, loudly
            log.exception("export pass failed")
            count = 0
        if count:
            log.info("exported %d rows; watermark %s", count, exporter.watermark())
        if once:
            return
        time.sleep(interval_s)
