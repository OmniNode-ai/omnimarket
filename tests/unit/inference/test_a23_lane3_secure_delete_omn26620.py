# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 7 (AC119): a removed key is gone from the file.

SQLite frees a deleted row's page without clearing it, so ``strings
delegation.sqlite`` still found a key after ``onex models add`` failed and
removed it (``PRAGMA secure_delete`` was 0). Each case below adds a synthetic
key, takes it away one way and scans every byte of the database and of its
journal files for the key.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    open_local_credentials,
    register_local_byok_credential,
    revoke_local_byok_credential,
)

pytestmark = pytest.mark.unit

_FIRST = "sk-or-v1-" + "a1b2c3d4" * 6
_SECOND = "sk-or-v1-" + "z9y8x7w6" * 6


def _file_bytes(db: Path) -> bytes:
    """Every byte the database holds on disk: the file and its side files."""
    blobs = [p.read_bytes() for p in db.parent.iterdir() if p.name.startswith(db.name)]
    return b"".join(blobs)


def test_a_revoked_key_is_not_left_in_a_freed_page(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    register_local_byok_credential("openrouter", _FIRST, db_path=db)
    assert _FIRST.encode() in _file_bytes(
        db
    )  # positive control: the scan can see a key
    assert revoke_local_byok_credential("openrouter", db_path=db) == 1
    assert _FIRST.encode() not in _file_bytes(db)


def test_a_replaced_key_is_not_left_in_a_freed_page(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    register_local_byok_credential("openrouter", _FIRST, db_path=db)
    register_local_byok_credential("openrouter", _SECOND, db_path=db)
    blob = _file_bytes(db)
    assert _SECOND.encode() in blob
    assert _FIRST.encode() not in blob


def test_a_key_deleted_through_the_secret_store_is_gone(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    store = LocalByokCredentialStore(db)
    ref = "local-byok-openrouter-00000000"
    assert asyncio.run(store.set_secret(ref, _FIRST))
    assert _FIRST.encode() in _file_bytes(db)
    assert asyncio.run(store.delete_secret(ref))
    assert _FIRST.encode() not in _file_bytes(db)


def test_every_connection_that_writes_credentials_has_secure_delete_on(
    tmp_path: Path,
) -> None:
    conn = open_local_credentials(tmp_path / "delegation.sqlite")
    try:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    finally:
        conn.close()


def test_the_openai_compatible_adapter_connection_clears_what_it_frees(
    tmp_path: Path,
) -> None:
    from omnimarket.handlers import openai_compatible_endpoint_adapter as adapter

    open_local_credentials(tmp_path / "delegation.sqlite").close()
    conn = adapter._connect(tmp_path / "delegation.sqlite")
    try:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    finally:
        conn.close()
