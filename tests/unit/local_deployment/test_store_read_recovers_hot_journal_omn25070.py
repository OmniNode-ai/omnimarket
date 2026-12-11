# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A writer killed mid-transaction must not lock onex's readers out (OMN-25070).

On 2026-12-03 an upgrade to omninode-onex 0.0.2 left a rollback journal next to
``~/.omninode/delegation/delegation.sqlite``: a writer stopped partway through a
transaction. Every reader opened the store ``mode=ro``, and a read-only
connection cannot roll a hot journal back, so ``onex dashboard start`` and
``onex dashboard status`` failed with "attempt to write a readonly database"
until the file was repaired by hand.

Failure modes caught:
- a reader that cannot read a store a killed writer left behind (the Mac case);
- the shared read open creating a missing store;
- the shared read open letting a statement change the store.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.inference.local_byok_credential_adapter import (
    LOCAL_CREDENTIAL_TABLE,
    open_local_credentials,
)
from omnimarket.local_deployment import tenant_identity
from omnimarket.nodes.node_model_setup_effect import credential_read_adapter

_WRITER = (
    "import sqlite3, sys, time\n"
    "c = sqlite3.connect(sys.argv[1])\n"
    "c.execute('PRAGMA cache_size = 10')\n"
    "c.execute('BEGIN')\n"
    "c.execute('UPDATE filler SET x = randomblob(2000)')\n"
    "print('mid', flush=True)\n"
    "time.sleep(120)\n"
)


def _kill_a_writer_mid_transaction(db: Path) -> None:
    """Leave a hot rollback journal the way a killed onex process does."""
    writer = subprocess.Popen(
        [sys.executable, "-c", _WRITER, str(db)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert writer.stdout is not None
        assert writer.stdout.readline().strip() == "mid"
    finally:
        os.kill(writer.pid, signal.SIGKILL)
        writer.wait()
    journal = db.with_name(db.name + "-journal")
    assert journal.is_file()
    assert journal.stat().st_size > 0


@pytest.fixture
def store(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """A delegation store holding one credential and the tenant identity."""
    db = tmp_path / "delegation.sqlite"
    conn = open_local_credentials(db)
    try:
        conn.execute(
            f"INSERT INTO {LOCAL_CREDENTIAL_TABLE} (secret_ref, provider, secret_value) "
            "VALUES ('ref-1', 'example', 'value-1')"
        )
        conn.execute(tenant_identity._IDENTITY_DDL)
        tenant = str(uuid4())
        conn.execute(
            f"INSERT INTO {tenant_identity.LOCAL_DEPLOYMENT_IDENTITY_TABLE} "
            "(key, value, recorded_at) VALUES (?, ?, ?)",
            (
                tenant_identity.LOCAL_TENANT_IDENTITY_KEY,
                tenant,
                datetime.now(UTC).isoformat(),
            ),
        )
        conn.execute("CREATE TABLE filler (x BLOB)")
        conn.executemany(
            "INSERT INTO filler VALUES (?)", [(os.urandom(2000),) for _ in range(1500)]
        )
        conn.commit()
    finally:
        conn.close()
    return db, tenant


@pytest.mark.unit
def test_credential_read_after_a_killed_writer(store: tuple[Path, str]) -> None:
    db, _ = store
    _kill_a_writer_mid_transaction(db)
    assert credential_read_adapter.secret_value(db, "ref-1") == "value-1"


@pytest.mark.unit
def test_tenant_identity_read_after_a_killed_writer(store: tuple[Path, str]) -> None:
    db, tenant = store
    _kill_a_writer_mid_transaction(db)
    identity = tenant_identity.read_local_tenant_identity(db_path=db)
    assert identity is not None
    assert str(identity.tenant_uuid) == tenant


@pytest.mark.unit
def test_store_read_never_creates_a_missing_store(tmp_path: Path) -> None:
    from omnimarket.handlers.adapter_sqlite_existing_read import (
        connect_existing_for_read,
    )

    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        connect_existing_for_read(missing)
    assert not missing.exists()


@pytest.mark.unit
def test_store_read_refuses_writes(store: tuple[Path, str]) -> None:
    from omnimarket.handlers.adapter_sqlite_existing_read import (
        connect_existing_for_read,
    )

    db, _ = store
    conn = connect_existing_for_read(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM filler")
    finally:
        conn.close()
    check = sqlite3.connect(db)
    try:
        assert check.execute("SELECT count(*) FROM filler").fetchone()[0] == 1500
    finally:
        check.close()
