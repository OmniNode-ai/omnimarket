# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f2, items 1, 2 and 6: damage is one sentence everywhere.

Reviewer g3 found `onex secret list` and `onex delegate` ending in a traceback on a
damaged delegation.sqlite, and a 0-byte file read as an empty setup (keys silently gone).

Failure modes: secret list prints a traceback (F1); delegate prints SQLite's own words
(F2); a 0-byte file reads as "no keys" with exit 0 (F3); a busy database is called damaged (F4).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import secret_group

# Amended 2026-12-07 (OMN-26620, Canonical File Shape OMN-20304): the settings
# damage words and error moved to their own handler module; nothing else changed.
from omnimarket.handlers.local_settings_file import (
    SETTINGS_UNREADABLE_START,
    LocalSettingsUnreadableError,
)
from omnimarket.inference.local_byok_credential_adapter import (
    open_local_credentials,
    register_local_byok_credential,
)
from omnimarket.local_deployment import tenant_identity
from omnimarket.projection import sqlite_database

pytestmark = pytest.mark.unit

BAD_WORDS = ("Traceback", "DatabaseError", "malformed", "not a database")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / ".omninode" / "delegation" / "delegation.sqlite"
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", db)
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    return db


def _populate(db: Path) -> None:
    sqlite_database.SqliteDatabaseAdapter(db)._connect().close()
    for provider in ("openai", "zai"):
        register_local_byok_credential(
            provider, f"sk-fake-{provider}-" + "x" * 60, db_path=db
        )


def _damage(db: Path) -> None:
    _populate(db)
    whole = db.read_bytes()
    assert len(whole) > 5000
    db.write_bytes(whole[:5000])


def test_secret_list_on_a_damaged_file_is_one_sentence(home: Path) -> None:
    _damage(home)
    result = CliRunner().invoke(secret_group, ["list"])
    assert result.exit_code != 0
    assert SETTINGS_UNREADABLE_START in result.output
    assert not any(word in result.output for word in BAD_WORDS), result.output
    assert not isinstance(result.exception, LocalSettingsUnreadableError)


def test_the_identity_reader_names_damage_not_sqlite(home: Path) -> None:
    _damage(home)
    with pytest.raises(LocalSettingsUnreadableError) as caught:
        tenant_identity.read_local_tenant_identity(db_path=home)
    assert SETTINGS_UNREADABLE_START in str(caught.value)
    # The installed onex delegate catches the identity error type; it must still be one.
    assert isinstance(caught.value, tenant_identity.LocalTenantIdentityError)


def test_a_busy_identity_read_is_not_called_damage(home: Path) -> None:
    _populate(home)
    import sqlite3

    holder = sqlite3.connect(str(home), timeout=0.1)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            tenant_identity._read_rows_read_only(home, "x", {"a": "b"})
    finally:
        holder.rollback()
        holder.close()


def test_a_zero_byte_file_that_held_keys_is_damage_not_an_empty_setup(
    home: Path,
) -> None:
    # Amended by fixer f9: a bare 0-byte file is a first run (test_a23_f9_zero_byte_first_run);
    # it is damage only when the saved model tests show keys were stored.
    home.parent.mkdir(parents=True, exist_ok=True)
    home.write_bytes(b"")
    (home.parent / "model_tests.json").write_text(
        '{"openai": {"provider": "openai", "tested_at": "2026-12-05T00:00:00+00:00"}}',
        encoding="utf-8",
    )
    with pytest.raises(LocalSettingsUnreadableError):
        open_local_credentials(home)
    result = CliRunner().invoke(secret_group, ["list"])
    assert result.exit_code != 0
    assert SETTINGS_UNREADABLE_START in result.output


def test_a_missing_settings_file_is_still_a_fresh_setup(home: Path) -> None:
    assert not home.exists()
    open_local_credentials(home).close()
    assert home.stat().st_size > 0


def test_onex_delegate_on_a_damaged_file_is_one_sentence(
    home: Path, tmp_path: Path
) -> None:
    onex = Path(sys.executable).parent / "onex"
    if not onex.exists():
        pytest.skip("no onex console script beside this python")
    _damage(home)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HOME"] = str(tmp_path)
    done = subprocess.run(
        [str(onex), "delegate", "say hi"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    said = done.stdout + done.stderr
    assert done.returncode != 0, said
    assert SETTINGS_UNREADABLE_START in said, said
    assert not any(word in said for word in BAD_WORDS), said
