# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 6 (AC118): a damaged settings database is named.

A delegation.sqlite cut to 5 KB made ``onex models list`` end in a traceback
("sqlite3.DatabaseError: database disk image is malformed"). The onex CLI now
says what happened and what to do, with no traceback and a non-zero exit.

Failure modes: the traceback reaches the customer (R6a); the exit is 0 (R6b);
a busy/locked database is mistaken for a damaged one and the customer is told
to move it aside (R6c); a healthy database is reported damaged (R6d).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialError,
    open_local_credentials,
    register_local_byok_credential,
)
from omnimarket.projection import sqlite_database

pytestmark = pytest.mark.unit

SENTENCE = (
    "onex could not read its settings file ({where}). It may be damaged. "
    "Move it aside and run onex setup again; your keys will need to be added again."
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / ".omninode" / "delegation" / "delegation.sqlite"
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", db)
    # tests/conftest.py points the adapter at a per-test store; this test wants its own.
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    return db


def _damage(db: Path) -> None:
    for provider in ("openrouter", "openai", "anthropic", "zai"):
        register_local_byok_credential(
            provider, f"sk-fake-{provider}-" + "x" * 60, db_path=db
        )
    whole = db.read_bytes()
    assert len(whole) > 5000  # the cut below really removes pages
    db.write_bytes(whole[:5000])


@pytest.mark.parametrize("args", [["list"], ["list", "--json"]])
def test_a_damaged_settings_file_is_named_with_the_fix(
    home: Path, args: list[str]
) -> None:
    _damage(home)
    result = CliRunner().invoke(models_group, args)
    assert result.exit_code != 0  # R6b
    said = result.output
    assert "Traceback" not in said
    assert "DatabaseError" not in said
    assert "malformed" not in said
    assert (
        SENTENCE.format(where=str(home)) in said
        or SENTENCE.format(where="~/.omninode/delegation/delegation.sqlite") in said
    ), said
    assert not isinstance(result.exception, sqlite3.DatabaseError)


def test_a_healthy_settings_file_is_not_reported_damaged(home: Path) -> None:
    register_local_byok_credential("openrouter", "sk-fake-" + "y" * 50, db_path=home)
    result = CliRunner().invoke(models_group, ["list"])
    assert "could not read its settings file" not in result.output  # R6d


def test_a_locked_database_is_not_called_damaged(home: Path) -> None:
    register_local_byok_credential("openrouter", "sk-fake-" + "z" * 50, db_path=home)
    holder = sqlite3.connect(home)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError) as seen:
            # ``timeout`` is the adapter's own; a lock must stay a lock (R6c).
            open_local_credentials(home)
        assert not isinstance(seen.value, LocalByokCredentialError)
    finally:
        holder.rollback()
        holder.close()
