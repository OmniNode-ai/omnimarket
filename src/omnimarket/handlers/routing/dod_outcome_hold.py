# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Held DoD outcome join for the Postgres reader (OMN-26152).

The routing consumers read the (task type, tenant) join once per delegation, and
the unchanged answer was fetched, built into dicts and joined every time. This
holder keeps the joined rows and re-reads only when a cheap revision probe of
either source (row count, newest timestamp, decided count) has moved, so the
answer always equals a fresh read.

OMN-28296: every read runs on one thread. The verdict table is read whole, a
routing decision runs on whichever worker thread is free, and glibc keeps the
buffers of a large read in the area of the thread that made it. Measured with
90,000 verdicts and a table that moves between reads: 804 MiB resident after 32
worker threads had read it, 311 MiB and flat on one thread. The callers share the
two connections, so their queries already took turns. The ledger writer had the
same fault (OMN-27896, handlers/work_ledger_append_thread.py).
"""

from __future__ import annotations

import importlib
import threading
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from queue import SimpleQueue
from typing import Any

HELD_JOIN_LIMIT = 64

Row = dict[str, object]
JoinFn = Callable[[list[Row], list[Row]], list[Row]]


class DodReadThread:
    """Runs every read on one thread, started by the first read. One by construction and not a
    pool with a size: a second thread would keep a second set of buffers."""

    def __init__(self) -> None:
        self._asked: SimpleQueue[tuple[Future[list[Row]], Callable[[], list[Row]]]] = (
            SimpleQueue()
        )
        self._starting = threading.Lock()
        self._thread: threading.Thread | None = None

    def run(self, read: Callable[[], list[Row]]) -> list[Row]:
        with self._starting:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._serve, name="dod-outcome-read", daemon=True
                )
                self._thread.start()
        answer: Future[list[Row]] = Future()
        self._asked.put((answer, read))
        return answer.result()

    def _serve(self) -> None:
        while True:
            answer, read = self._asked.get()
            try:
                answer.set_result(read())
            except BaseException as failure:
                answer.set_exception(failure)
            del answer, read  # hold no rows while waiting for the next read


_READ_THREAD = DodReadThread()


class HeldDodOutcomeJoin:
    def __init__(
        self,
        *,
        get_conn: Callable[[str], Any],
        delegation_dsn: str,
        verdict_dsn: str,
        verdict_sql: str,
        delegation_sql: str,
        verdict_revision_sql: str,
        delegation_revision_sql: str,
        tenant_guc: str,
        join: JoinFn,
    ) -> None:
        self._get_conn = get_conn
        self._delegation_dsn = delegation_dsn
        self._verdict_dsn = verdict_dsn
        self._verdict_sql = verdict_sql
        self._delegation_sql = delegation_sql
        self._verdict_revision_sql = verdict_revision_sql
        self._delegation_revision_sql = delegation_revision_sql
        self._tenant_guc = tenant_guc
        self._join = join
        self._held: dict[tuple[str, str], tuple[tuple[object, ...], list[Row]]] = {}
        self._held_verdicts: tuple[tuple[object, ...], list[Row]] | None = None

    def _read_verdicts(
        self, verdict_conn: Any, verdict_revision: tuple[object, ...]
    ) -> list[Row]:
        """The verdict table does not depend on the key, so one read at a revision serves every
        (task type, tenant): a moved revision reads it once, not once per key."""
        held = self._held_verdicts
        if held is not None and held[0] == verdict_revision:
            return held[1]
        extras = importlib.import_module("psycopg2.extras")

        with verdict_conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
            cur.execute(self._verdict_sql)
            verdicts = [dict(row) for row in cur.fetchall()]
        self._held_verdicts = (verdict_revision, verdicts)
        return verdicts

    def read(self, *, task_type: str, tenant_id: str) -> list[Row]:
        return _READ_THREAD.run(partial(self._read, task_type, tenant_id))

    def _read(self, task_type: str, tenant_id: str) -> list[Row]:
        extras = importlib.import_module("psycopg2.extras")

        key = (task_type, tenant_id)
        verdict_conn = self._get_conn(self._verdict_dsn)
        with verdict_conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
            cur.execute(self._verdict_revision_sql)
            probe = cur.fetchone() or {}
        verdict_revision = (
            probe.get("rev_count"),
            probe.get("rev_newest"),
            probe.get("rev_decided"),
        )
        if not probe.get("rev_count"):
            self._held.pop(key, None)
            self._held_verdicts = None
            return []

        conn = self._get_conn(self._delegation_dsn)
        conn.autocommit = False
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT set_config(%s, %s, true)", (self._tenant_guc, tenant_id)
                )
                params = {"task_type": task_type, "tenant_id": tenant_id}
                cur.execute(self._delegation_revision_sql, params)
                dprobe = cur.fetchone() or {}
                revision = (
                    *verdict_revision,
                    dprobe.get("rev_count"),
                    dprobe.get("rev_newest"),
                )
                held = self._held.get(key)
                if held is not None and held[0] == revision:
                    conn.commit()
                    return [dict(row) for row in held[1]]
                verdicts = self._read_verdicts(verdict_conn, verdict_revision)
                run_ids = sorted(
                    {
                        str(v["delegation_correlation_id"]).strip().lower()
                        for v in verdicts
                        if v.get("delegation_correlation_id")
                    }
                )
                if not run_ids:
                    conn.commit()
                    return []
                cur.execute(self._delegation_sql, {**params, "run_ids": run_ids})
                delegations = [dict(row) for row in cur.fetchall()]
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.autocommit = True
        joined = self._join(delegations, verdicts)
        if len(self._held) >= HELD_JOIN_LIMIT:
            self._held.pop(next(iter(self._held)))
        self._held[key] = (revision, joined)
        return [dict(row) for row in joined]
