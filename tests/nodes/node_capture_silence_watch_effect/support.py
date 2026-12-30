# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scratch Postgres, a fake settings store and the node run through its own reader and handler (OMN-28247)."""

from __future__ import annotations

import asyncio
import atexit
import importlib
import json
import shutil
import socket
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from omnimarket.handlers import operating_limits
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.nodes.node_capture_silence_watch_effect.handlers import (
    handler_capture_silence_watch as handler_module,
)
from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    ModelCaptureWatchEvaluation,
    ModelCaptureWatchTrigger,
)

# On a multiple of nothing in particular: the bucket tests compute their own border from it.
NOW = datetime(2026, 12, 23, 18, 0, 10, tzinfo=UTC)
CHANNEL = "C0TESTCHANNEL"
# the driver ships no type stubs
psycopg2 = importlib.import_module("psycopg2")


def hosts(*entries: tuple[str, ...]) -> list[dict[str, Any]]:
    """``("name", "alias", ...)`` per host, in the shape of the record."""
    return [{"name": names[0], "aliases": list(names[1:])} for names in entries]


class Store:
    """The injected settings store: one document for whatever record is asked for.

    It stands for a store whose record has the look beyond the window switched on; ``look=None`` leaves the key out.
    """

    def __init__(
        self, listed: object = None, *, mode: str = "doc", look: object = True
    ) -> None:
        self.listed, self.mode, self.look = listed, mode, look
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if self.mode == "raise":
            raise ConnectionError("settings store did not answer")
        if self.mode == "unset":
            return None
        if self.mode == "no_document":
            return {"overlay_id": overlay_id}
        document: dict[str, Any] = {"hosts": self.listed}
        if self.look is not None:
            document["look_beyond_window"] = self.look
        return {"overlay_id": overlay_id, "document": document}


# taken at import, before the suite stands its own limits store in for every test
_PROCESS_STORE = operating_limits._process_store


def use_process_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """The record is read through the store the process declares, not through the suite's limits store."""
    monkeypatch.setattr(operating_limits, "_process_store", _PROCESS_STORE)


def use_store(monkeypatch: pytest.MonkeyPatch, store: Store | None) -> None:
    use_process_store(monkeypatch)
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: store
    )


def use_lane_store(monkeypatch: pytest.MonkeyPatch, store: Store | None) -> list[bool]:
    """No store is declared; the lane's snapshot store is ``store``. Returns one entry per lane read."""
    reads: list[bool] = []
    use_store(monkeypatch, None)

    def lane(*_args: Any, **kwargs: Any) -> Any:
        reads.append(bool(kwargs.get("own_reader")))
        return None if store is None else SimpleNamespace(store=store)

    monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", lane)
    return reads


def use_expected_list(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """A readable list of hosts without aliases."""
    use_store(monkeypatch, Store(hosts(*((name,) for name in names))))


def use_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_module,
        "resolve_api_key_loop_safe",
        lambda *_a, **_k: SecretStr(CHANNEL),
    )


@lru_cache(maxsize=1)
def _cluster() -> str:
    initdb, pg_ctl = shutil.which("initdb"), shutil.which("pg_ctl")
    if not initdb or not pg_ctl:
        found = sorted(Path("/usr/lib/postgresql").glob("*/bin"))
        if not found:
            pytest.fail("no initdb/pg_ctl: the reader tests need a real Postgres")
        initdb, pg_ctl = str(found[-1] / "initdb"), str(found[-1] / "pg_ctl")
    root = tempfile.mkdtemp(prefix="capw", dir="/tmp")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run(
        [initdb, "-D", f"{root}/data", "-U", "postgres", "--auth=trust", "--no-sync"],
        check=True,
        capture_output=True,
    )
    options = (
        f"-c listen_addresses='' -c unix_socket_directories={root} "
        f"-c port={port} -c fsync=off"
    )
    log = f"{root}/log"
    subprocess.run(
        [pg_ctl, "-D", f"{root}/data", "-w", "-l", log, "-o", options, "start"],
        check=True,
        capture_output=True,
    )

    def stop() -> None:
        subprocess.run(
            [pg_ctl, "-D", f"{root}/data", "-m", "immediate", "stop"],
            check=False,
            capture_output=True,
        )
        shutil.rmtree(root, ignore_errors=True)

    atexit.register(stop)
    return f"postgresql://postgres@/{{db}}?host={root}&port={port}"


class Database:
    """The two relations the node reads, in a database of its own."""

    def __init__(self, *, hook_view: str = "ok") -> None:
        name = f"c_{uuid4().hex}"
        self._execute(
            _cluster().format(db="postgres"), [(f"CREATE DATABASE {name}", None)]
        )
        self.dsn = _cluster().format(db=name)
        statements: list[tuple[str, tuple[Any, ...] | None]] = [
            ("CREATE SCHEMA omninode_internal", None),
            (
                "CREATE TABLE omninode_internal.work_ledger_rows "
                "(row_ts timestamptz, raw_row text)",
                None,
            ),
            (
                "CREATE TABLE omninode_internal.hook_base "
                "(emitted_at timestamptz, host text)",
                None,
            ),
        ]
        if hook_view == "breaks_off":
            statements.append(
                (
                    "CREATE FUNCTION omninode_internal.cut(v text) RETURNS text "
                    "LANGUAGE plpgsql STABLE AS "
                    "$$ BEGIN RAISE EXCEPTION 'read broke off'; END $$",
                    None,
                )
            )
        if hook_view != "missing":
            column = (
                "omninode_internal.cut(host) AS host"
                if hook_view == "breaks_off"
                else "host"
            )
            statements.append(
                (
                    "CREATE VIEW omninode_internal.claude_hook_events AS "
                    f"SELECT emitted_at, {column} FROM omninode_internal.hook_base",
                    None,
                )
            )
        self._execute(self.dsn, statements)

    @staticmethod
    def _execute(
        dsn: str, statements: list[tuple[str, tuple[Any, ...] | None]]
    ) -> None:
        connection = psycopg2.connect(dsn)
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                for statement, params in statements:
                    cursor.execute(statement, params)
        finally:
            connection.close()

    def hook(self, *rows: tuple[str, float]) -> Database:
        """``(host, seconds before NOW)``."""
        self._execute(
            self.dsn,
            [
                (
                    "INSERT INTO omninode_internal.hook_base VALUES (%s, %s)",
                    (NOW - timedelta(seconds=age), host),
                )
                for host, age in rows
            ],
        )
        return self

    def ledger(self, *rows: tuple[str, float]) -> Database:
        self._execute(
            self.dsn,
            [
                (
                    "INSERT INTO omninode_internal.work_ledger_rows VALUES (%s, %s)",
                    (NOW - timedelta(seconds=age), f"x | S | principal={who} | t"),
                )
                for who, age in rows
            ],
        )
        return self


class NamedFaultReader(handler_module.PostgresCaptureWatchReader):
    """The real reader whose one read fails, or whose second read leaves an asked name out.

    ``first_raises`` breaks the first read while the second would still answer.
    """

    def __init__(self, *, dsn: str, fault: str, gone: str | None = None) -> None:
        super().__init__(dsn=dsn)
        self.fault = fault
        self.gone = gone
        self.looks: list[tuple[str, ...]] = []

    def read(self, source: Any, *, active_since: datetime) -> Any:
        if self.fault == "first_raises" and source.expected_hosts_record:
            raise ConnectionError("first read broke off")
        return super().read(source, active_since=active_since)

    def read_named(self, source: Any, *, names: tuple[str, ...]) -> Any:
        self.looks.append(names)
        if self.fault == "raises":
            raise ConnectionError("second read broke off")
        full = super().read_named(source, names=names)
        if self.fault != "leaves_out":
            return full
        gone = self.gone or names[-1]
        return type(full)(
            answered=tuple(name for name in full.answered if name != gone),
            rows=tuple(row for row in full.rows if row.actor != gone),
        )


@dataclass
class Tick:
    evaluation: ModelCaptureWatchEvaluation
    sends: list[tuple[str, dict[str, Any]]]

    @property
    def hook(self) -> list[Any]:
        return [
            v
            for v in self.evaluation.verdicts
            if v.source_id == "hook_events" and v.scope == "actor"
        ]

    @property
    def source(self) -> Any:
        return next(
            v
            for v in self.evaluation.verdicts
            if v.source_id == "hook_events" and v.scope == "source"
        )

    @property
    def alarms(self) -> list[Any]:
        return [d for d in self.evaluation.deliveries if d.source_id == "hook_events"]

    def states(self) -> list[tuple[str, str, float | None, bool]]:
        return [
            (v.actor, str(v.state), v.age_seconds, getattr(v, "expected", False))
            for v in self.hook
        ]

    def text(self, key: str) -> str:
        return next(
            str(p["text"])
            for t, p in self.sends
            if "slack-publish" in t and p["idempotency_key"] == key
        )


def tick(
    database: Database,
    *,
    after: float = 0,
    reader: Any = None,
) -> Tick:
    """One run of the real handler over the real reader of ``database``."""
    sends: list[tuple[str, dict[str, Any]]] = []
    handler = handler_module.HandlerCaptureSilenceWatch(
        reader=reader or handler_module.PostgresCaptureWatchReader(dsn=database.dsn),
        event_publisher=lambda topic, payload: sends.append(
            (topic, json.loads(payload))
        ),
        clock=lambda: NOW.timestamp() + after,
        host="test-host",
    )
    evaluation = asyncio.run(handler.handle(ModelCaptureWatchTrigger()))
    return Tick(evaluation=evaluation, sends=sends)


def check_sends(
    evaluation: ModelCaptureWatchEvaluation,
    sends: list[tuple[str, dict[str, Any]]],
) -> None:
    """The raw send list against the evaluation, one for one, before anything is keyed."""
    commands = [p for t, p in sends if "slack-publish" in t]
    beats = [p for t, p in sends if "automation-heartbeat" in t]
    terminals = [p for t, p in sends if "capture-silence-watch-evaluated" in t]
    assert len(sends) == len(commands) + len(beats) + len(terminals), "a stray topic"
    assert len(beats) == 1, "not exactly one heartbeat"
    assert len(terminals) == 1, "not exactly one terminal evaluation"
    assert terminals[0] == json.loads(evaluation.model_dump_json()), "terminal differs"
    actors = sum(v.scope == "actor" for v in evaluation.verdicts)
    assert beats[0]["demand_count"] == actors, "heartbeat demand differs"
    sent = Counter(p["idempotency_key"] for p in commands)
    rows = Counter(d.idempotency_key for d in evaluation.deliveries)
    assert not set(sent) - set(rows), "a command no delivery row names"
    assert not set(rows) - set(sent), "a delivery row without its command"
    assert sent == rows, "key multiplicity differs"
    assert all(d.published and d.error is None for d in evaluation.deliveries), (
        "a delivery row is not successful"
    )
    for row in evaluation.deliveries:
        matching = [p for p in commands if p["idempotency_key"] == row.idempotency_key]
        for command in matching:
            assert command["channel"] == CHANNEL
            assert (row.actor or row.source_id) in command["text"], "text names another"
