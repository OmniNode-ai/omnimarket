# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The append step refuses a second open runner CLAIM of one lane name (OMN-28694).

The real append handler on both bindings of its store: the in-process one, and
``work_ledger_rows`` in a test database with one connection for each of two serves. The database
is one of each test's own, in a cluster from ``initdb`` or on the ``INTEGRATION_POSTGRES_*`` server;
never a shared ledger.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlsplit, urlunsplit
from uuid import UUID, uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_work_ledger_append_effect import (
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    LEDGER_NAME,
    PostgresLedgerStore,
    ReducerBusJudge,
    projection_latest_row_types,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
    terminal_row,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

_WRITER = "developer"
_MIGRATIONS = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_work_ledger/migrations"
)


def _environment_dsn() -> str | None:
    secret = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not secret:
        return None
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(secret)}@{host}:{port}/{db}"


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """A DSN of a test database: the integration one, else a throwaway cluster of its own."""
    dsn = _environment_dsn()
    if dsn is not None:
        yield dsn
        return
    if shutil.which("initdb") is None or shutil.which("pg_ctl") is None:
        pytest.skip("no test database: no integration password and no initdb")
    root = Path(tempfile.mkdtemp(prefix="olc"))
    data = root / "data"
    subprocess.run(
        ["initdb", "-D", str(data), "-U", "postgres", "-A", "trust"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            str(data),
            "-o",
            f"-k {root} -c listen_addresses=''",
            "-l",
            str(root / "pg.log"),
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
    )
    try:
        yield f"postgresql://postgres@/postgres?host={root}"
    finally:
        subprocess.run(
            ["pg_ctl", "-D", str(data), "-m", "immediate", "stop"],
            check=False,
            capture_output=True,
        )
        shutil.rmtree(root, ignore_errors=True)


async def _database(admin_dsn: str, name: str, *, drop: bool = False) -> None:
    """Make (or drop) one database and give it the ledger's migrations."""
    admin = await asyncpg.connect(admin_dsn)
    try:
        if drop:
            await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
            return
        await admin.execute(f"CREATE DATABASE {name}")
        await admin.execute(
            "DO $$ BEGIN CREATE ROLE omninode_runtime; "
            "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
        )
    finally:
        await admin.close()
    connection = await asyncpg.connect(_in_database(admin_dsn, name))
    try:
        await connection.execute("CREATE SCHEMA omninode_internal")
        for migration in sorted(_MIGRATIONS.glob("*.sql")):
            await connection.execute(migration.read_text(encoding="utf-8"))
    finally:
        await connection.close()


def _in_database(dsn: str, name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=f"/{name}"))


class Serves:
    """Two serves of one store, each with the setting's value, as two hosts run."""

    def __init__(self, binding: str, setting: str | None, dsn: str):
        self.memory = InMemoryBusLedgerStore() if binding == "memory" else None
        self.serves: list[Any] = []
        self.stores: list[Any] = []
        for name in ("h1", "h2"):
            serve = database_serve_handler(name, (_WRITER,), "operator")
            if self.memory is not None:
                store: Any = self.memory
                judge: Any = InMemoryBusLedgerJudge()
            else:
                store = PostgresLedgerStore(
                    dsn,
                    latest_row_types=projection_latest_row_types(),
                    window_hours=48,
                )
                judge = ReducerBusJudge(store, ledger_name=LEDGER_NAME)
            serve.bind_bus(store, judge, None)
            apply_setting(serve, setting)
            self.serves.append(serve)
            self.stores.append(store)

    def send(self, *rows: str, host: int = 0, request_id: UUID | None = None) -> Any:
        request_id = request_id or uuid4()
        text = "\n".join(row.replace("{req}", str(request_id)) for row in rows)
        return self.serves[host].handle(
            ModelWorkLedgerAppendRequest(
                request_id=request_id,
                rows=text,
                requested_by_lane="lane",
                requesting_host="lab-host",
                requested_at=datetime.now(UTC),
            ),
            writer_principal=_WRITER,
        )

    def text(self) -> str:
        return str(self.stores[0].text())


@pytest.fixture(params=["memory", "postgres"])
def serves(request: pytest.FixtureRequest) -> Iterator[Any]:
    binding = str(request.param)
    admin, dsn, name = "", "", f"olc_{uuid4().hex[:12]}"
    if binding == "postgres":
        admin = request.getfixturevalue("database")
        asyncio.run(_database(admin, name))
        dsn = _in_database(admin, name)
    try:
        yield lambda setting="refuse": Serves(binding, setting, dsn)
    finally:
        if binding == "postgres":
            asyncio.run(_database(admin, name, drop=True))


def _refused(answer: Any, *runs: str) -> None:
    assert answer.status == "refused", (answer.status, answer.message)
    assert "lane-open" in answer.message, answer.message
    for run in runs:
        assert run in answer.message, answer.message


def _kinds(ledger: Any, name: str) -> list[str]:
    """The kinds of the stored rows that carry ``name``."""
    rows = [line for line in ledger.text().splitlines() if name in line]
    return [row.split(" | ")[1] for row in rows]


@pytest.mark.parametrize("setting", [None, "off"])
def test_one_open_claim_per_lane_append_setting_off_changes_nothing(
    serves: Any, setting: str | None
) -> None:
    ledger, lane = serves(setting), new_lane()
    for run, minute in (("rlane-a-1", "00"), ("rlane-a-2", "01")):
        answer = ledger.send(claim_row(lane, run, f"2026-12-01T10:{minute}:00Z"))
        assert answer.status == "accepted", answer.message


def test_one_open_claim_per_lane_append_refuses_the_second_and_stores_nothing(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    first = ledger.send(claim_row(lane, "rlane-a-700bdc", "2026-12-01T17:12:04Z"))
    assert first.status == "accepted", first.message
    second = ledger.send(
        claim_row(lane, "rlane-a-c8e50c", "2026-12-01T17:12:10Z"), host=1
    )
    _refused(second, "rlane-a-700bdc")
    # No CLAIM of it: the one row that names it is the kept refusal (OMN-28694).
    assert _kinds(ledger, "rlane-a-c8e50c") == ["STATUS"]


def test_one_open_claim_per_lane_append_a_closing_row_frees_the_name(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    closed = ledger.send(
        terminal_row(lane, "rlane-a-1", "2026-12-01T10:05:00Z", "2026-12-01T10:00:00Z")
    )
    assert closed.status == "accepted", closed.message
    after = ledger.send(claim_row(lane, "rlane-a-2", "2026-12-01T10:06:00Z"))
    assert after.status == "accepted", after.message
    third = ledger.send(claim_row(lane, "rlane-a-3", "2026-12-01T10:07:00Z"))
    _refused(third, "rlane-a-2")


def test_one_open_claim_per_lane_append_a_repeated_request_keeps_its_first_answer(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    held, turned = uuid4(), uuid4()
    first_row = claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z")
    second_row = claim_row(lane, "rlane-a-2", "2026-12-01T10:01:00Z")
    assert ledger.send(first_row, request_id=held).status == "accepted"
    _refused(ledger.send(second_row, request_id=turned), "rlane-a-1")
    assert ledger.send(first_row, request_id=held, host=1).status == "duplicate"
    _refused(ledger.send(second_row, request_id=turned, host=1), "rlane-a-1")


@pytest.mark.parametrize(
    "row",
    [
        {"ticket": "OMN-2", "parent_ticket": "OMN-1"},
        {"host": "cloud"},
        {"actor": "claude:opus:session"},
        {"run": None},
    ],
    ids=["child", "cloud", "not-the-runner", "no-run"],
)
def test_one_open_claim_per_lane_append_rows_outside_the_rule_stay(
    serves: Any, row: dict[str, Any]
) -> None:
    ledger, lane = serves(), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    options = {"run": "rlane-a-2", **row}
    run = options.pop("run")
    answer = ledger.send(claim_row(lane, run, "2026-12-01T10:01:00Z", **options))
    assert answer.status == "accepted", answer.message
    # The control: a second runner CLAIM of this name is refused, so the setting is read.
    _refused(
        ledger.send(claim_row(lane, "rlane-a-9", "2026-12-01T10:02:00Z")), "rlane-a-1"
    )


def test_one_open_claim_per_lane_append_two_at_once_admit_one(serves: Any) -> None:
    ledger = serves()
    for _ in range(5):
        lane = new_lane()
        start = threading.Barrier(2)

        def ask(host: int, lane: str = lane, start: threading.Barrier = start) -> Any:
            start.wait()
            row = claim_row(lane, f"rlane-{lane}-{host}", "2026-12-01T10:00:00Z")
            return ledger.send(row, host=host)

        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(ask, (0, 1)))
        assert sorted(str(a.status) for a in answers) == ["accepted", "refused"]


def test_one_open_claim_per_lane_append_judges_a_batch_in_order(serves: Any) -> None:
    ledger, lane = serves(), new_lane()
    answer = ledger.send(
        claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"),
        claim_row(lane, "rlane-a-2", "2026-12-01T10:00:01Z"),
    )
    _refused(answer, "rlane-a-1")
    assert _kinds(ledger, lane) == ["STATUS"]
