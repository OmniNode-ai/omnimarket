# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The db-standby condition against a throwaway PostgreSQL primary and standby (OMN-28366).

The pair lives in the test's own directory on loopback ports and is stopped afterwards; no other database is touched.
Skipped where the server binaries are absent. The alarm reads as a role with LOGIN and nothing else.
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_alarm.adapters.db_standby_adapters import (
    InMemoryDbStandbySettings,
    PostgresDbPrimaryReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_db_standby import (
    HandlerDbStandby,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    EnumDbStandbyOutcome,
    ModelDbStandbyCommand,
    ModelDbStandbyResult,
    ModelDbStandbySettings,
)


def _server_bin() -> Path | None:
    """The first directory that holds all three server programs: a lone ``pg_ctl`` wrapper on PATH is not one."""
    found = shutil.which("pg_ctl")
    candidates = [Path(found).resolve().parent] if found else []
    candidates.extend(
        each.parent
        for each in sorted(
            Path("/usr/lib/postgresql").glob("*/bin/pg_ctl"), reverse=True
        )
    )
    needed = ("initdb", "pg_ctl", "pg_basebackup")
    return next(
        (c for c in candidates if all((c / name).is_file() for name in needed)), None
    )


_BIN = _server_bin()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(_BIN is None, reason="no PostgreSQL server binaries"),
]

_SLOT = "throwaway_standby"
_MB = 1024**2


def _free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _run(*args: str) -> None:
    assert _BIN is not None
    done = subprocess.run(
        [str(_BIN / args[0]), *args[1:]], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"{args[0]}: {done.stdout}{done.stderr}"


def _sql(port: int, *statements: str) -> list[Any]:
    psycopg2: Any = __import__("psycopg2")
    with closing(
        psycopg2.connect(
            host="127.0.0.1", port=port, dbname="postgres", user="postgres"
        )
    ) as connection:
        connection.autocommit = True
        rows: list[Any] = []
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
                rows = cursor.fetchall() if cursor.description else []
        return rows


def _until(check: Callable[[], bool], seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "the throwaway pair did not settle"
        time.sleep(0.5)


class _Pair:
    def __init__(self, root: Path) -> None:
        self.primary = root / "primary"
        self.standby = root / "standby"
        self.log = root
        self.port = _free_port()
        self.standby_port = _free_port()

    def start(self, data: Path, port: int) -> None:
        options = (
            f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= "
            "-c wal_sender_timeout=0 -c max_wal_size=64MB -c fsync=off"
        )
        _run(
            "pg_ctl", "-D", str(data), "-o", options,
            "-l", str(self.log / f"{data.name}.log"), "-w", "start",
        )  # fmt: skip

    def stop(self, data: Path) -> None:
        _run("pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop")

    def streaming(self) -> bool:
        return _sql(self.port, "SELECT state FROM pg_stat_replication") == [
            ("streaming",)
        ]

    def write(self, megabytes: int) -> None:
        _sql(
            self.port,
            "CREATE TABLE IF NOT EXISTS filler (x text)",
            f"INSERT INTO filler SELECT repeat('x', 1024) FROM generate_series(1, {megabytes * 1024})",
        )


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[_Pair]:
    made = _Pair(tmp_path)
    _run("initdb", "-D", str(made.primary), "-U", "postgres", "--auth=trust")
    made.start(made.primary, made.port)
    try:
        _sql(
            made.port,
            f"SELECT pg_create_physical_replication_slot('{_SLOT}')",
            "CREATE ROLE alarm_reader LOGIN",
            "ALTER SYSTEM SET max_slot_wal_keep_size = '256MB'",
            "SELECT pg_reload_conf()",
        )
        _run(
            "pg_basebackup", "-h", "127.0.0.1", "-p", str(made.port), "-U", "postgres",
            "-D", str(made.standby), "-R", "-S", _SLOT, "-X", "stream", "-c", "fast",
        )  # fmt: skip
        made.start(made.standby, made.standby_port)
        _until(made.streaming)
        yield made
    finally:
        for data in (made.standby, made.primary):
            if (data / "postmaster.pid").exists():
                made.stop(data)


def test_a_throwaway_pair_stopped_lagging_piling_and_lost(
    pair: _Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("THROWAWAY_DB_PASSWORD", "unused-under-trust")
    streaks = InMemoryGrowthStreaks()
    handler = HandlerDbStandby(
        settings_source=InMemoryDbStandbySettings(
            ModelDbStandbySettings(
                host="127.0.0.1",
                port=pair.port,
                database="postgres",
                db_user="alarm_reader",
                password_ref="THROWAWAY_DB_PASSWORD",
                slot_name=_SLOT,
                max_behind_bytes=4 * _MB,
                max_retained_wal_bytes=48 * _MB,
                connect_timeout_seconds=10,
                persist_runs=2,
                streak_path="unused",
            )
        ),
        reader=PostgresDbPrimaryReader(),
        streaks=lambda _path: streaks,
        delivery=None,
    )

    def run() -> ModelDbStandbyResult:
        result = handler.handle(ModelDbStandbyCommand(correlation_id="proof"))
        sys.stdout.write(
            f"PROOF {result.outcome.value} alarms={result.alarms} waiting={result.reasons} | {result.evidence}\n"
        )
        return result

    def subjects(result: ModelDbStandbyResult) -> set[str]:
        return {line.split(": ", 1)[0] for line in result.alarms}

    standby = f"standby:{_SLOT}"

    # streaming and near
    assert run().outcome is EnumDbStandbyOutcome.OK

    # connected but not receiving: its receiver is frozen while the primary writes
    receiver = int(
        _sql(pair.standby_port, "SELECT pid FROM pg_stat_wal_receiver")[0][0]
    )
    os.kill(receiver, signal.SIGSTOP)
    try:
        pair.write(8)
        assert run().outcome is EnumDbStandbyOutcome.OK  # first breaching run waits
        behind = run()
        assert subjects(behind) == {standby}
        assert "behind" in behind.alarms[0]
    finally:
        os.kill(receiver, signal.SIGCONT)

    def caught_up() -> bool:
        return bool(
            _sql(
                pair.port,
                "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) < 1048576 "
                "FROM pg_replication_slots",
            )[0][0]
        )

    _until(caught_up)
    assert run().outcome is EnumDbStandbyOutcome.OK

    # stopped
    pair.stop(pair.standby)
    assert run().outcome is EnumDbStandbyOutcome.OK
    stopped = run()
    assert subjects(stopped) == {standby}
    assert "not connected" in stopped.alarms[0]

    # stopped and piling up log on the primary
    pair.write(64)
    assert subjects(run()) == {standby}
    piling = run()
    assert subjects(piling) == {standby, f"retained-wal:{_SLOT}"}

    # past the primary's bound: the log the standby needs is gone
    _sql(
        pair.port,
        "ALTER SYSTEM SET max_slot_wal_keep_size = '32MB'",
        "SELECT pg_reload_conf()",
    )
    pair.write(64)
    _sql(pair.port, "CHECKPOINT")
    lost = run()
    assert standby in subjects(lost)
    assert any("copied again" in line for line in lost.alarms)

    # no bound at all
    _sql(
        pair.port,
        "ALTER SYSTEM SET max_slot_wal_keep_size = -1",
        "SELECT pg_reload_conf()",
    )
    run()
    assert "wal-bound" in subjects(run())
