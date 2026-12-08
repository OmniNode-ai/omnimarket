# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger file as a read-only export of the database (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: once the serve writes to the database alone, the file is generated from the
database so the readers that still open it keep working, until nothing opens it and it is deleted.

ONE WRITER. Each pass takes the file judge's own lock (``.ledger_locks/<name>.<digest>.flock`` beside the
resolved file, the lock every writer and the roll take), appends the rows above its watermark in
``ledger_seq`` order to the file's current text, writes the result beside it, sets mode 0400 and renames it
over the resolved file (never over a symlink to it), then records the new watermark. The file judge's own
append opens the file for writing and is refused by the mode; a roll, which holds the same lock, never
interleaves with a pass.

THE WATERMARK. The highest ``ledger_seq`` the file holds, kept beside the file. It is written at the flip
(the database's head once every row of the file is in it) and never guessed: a pass with no watermark
refuses. A row is exported once.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import logging
import os
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Protocol

import asyncpg
import click

LOCK_DIRNAME = ".ledger_locks"
LOCK_SUFFIX = ".flock"
WATERMARK_SUFFIX = ".export-seq"
EXPORT_MODE = 0o400
PAGE_ROWS = 5000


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


def read_export_watermark(ledger: Path) -> int | None:
    try:
        return int(export_watermark_path(ledger).read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return None


def write_export_watermark(ledger: Path, seq: int) -> None:
    _write_atomic(export_watermark_path(ledger), f"{seq}\n", 0o644)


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
        self, rows: ProtocolExportRows, ledger: Path, *, lock_wait_s: float = 30.0
    ) -> None:
        self._rows = rows
        self._ledger = ledger
        self._lock_wait_s = lock_wait_s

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
        mark = self.watermark()
        if mark is None:
            raise ExportWatermarkMissingError(
                f"no export watermark at {self.watermark_path}: it is written at the flip, never guessed"
            )
        rows = self._rows.rows_after(mark, PAGE_ROWS)
        if not rows:
            return 0
        with self._locked() as held:
            if not held:
                return 0
            target = self.target
            text = target.read_text(encoding="utf-8")
            if text and not text.endswith("\n"):
                text += "\n"
            text += "".join(raw.rstrip("\n") + "\n" for _, raw in rows)
            _write_atomic(target, text, EXPORT_MODE)
            self.init_watermark(rows[-1][0])
        return len(rows)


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
    "export_watermark_path",
    "ledger_lock_path",
    "read_export_watermark",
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
        exporter = LedgerExporter(PostgresExportRows(resolve_db_url()), ledger)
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
