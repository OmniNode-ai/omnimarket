# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model-less tenant-pool key registered later never shadows the install's key (OMN-26859).

On h201 on 2026-12-03 ``resolve_local_byok_credential_ref('openrouter')`` named a
``cred_cli-run-a_openrouter_*`` row with no models and no chooser, registered by
``onex secret register-tenant-key --tenant cli-run-a`` (the dev check tenant's
fixture), ahead of the older ``cred_localinstall_openrouter_*`` row that holds the
chosen model, because the newest registration won. The newest registration still
wins among the install's own keys (OMN-26730); a row minted for another tenant is
not the install's key. Rows here are placeholders: no real key value.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from omnimarket.inference import local_byok_credential_adapter as credentials
from omnimarket.nodes.node_model_setup_effect import credential_read_adapter

pytestmark = pytest.mark.unit

CHOSEN = "nvidia/nemotron-3-ultra-550b-a55b:free"
FIXTURE_REF = "cred_cli-run-a_openrouter_ed6c00000000000000000000000000aa"


def _stamp(db: Path, ref: str, when: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        f"UPDATE {credentials.LOCAL_CREDENTIAL_TABLE} SET registered_at = ? WHERE secret_ref = ?",
        (when, ref),
    )
    conn.commit()
    conn.close()


def _seed(tmp_path: Path) -> tuple[Path, str]:
    db = tmp_path / "delegation.sqlite"
    real = credentials.register_local_byok_credential(
        "openrouter",
        "placeholder-key",
        model=CHOSEN,
        model_chosen_by=credentials.MODEL_CHOSEN_BY_CUSTOMER,
        db_path=db,
    )
    _stamp(db, real, "2026-11-20 10:00:00")
    conn = credentials.open_local_credentials(db)
    conn.execute(
        f"INSERT INTO {credentials.LOCAL_CREDENTIAL_TABLE} "
        "(secret_ref, provider, secret_value, registered_at) VALUES (?, ?, ?, ?)",
        (FIXTURE_REF, "openrouter", "placeholder-key", "2026-11-27 05:42:00"),
    )
    conn.commit()
    conn.close()
    return db, real


def test_model_less_fixture_key_registered_after_a_real_one_does_not_shadow_it(
    tmp_path: Path,
) -> None:
    db, real = _seed(tmp_path)
    assert (
        credentials.resolve_local_byok_credential_ref("openrouter", db_path=db) == real
    )
    assert credentials.resolve_local_byok_credential_models(
        "openrouter", db_path=db
    ) == (CHOSEN,)
    assert credential_read_adapter.credential_models("openrouter", db_path=db) == (
        CHOSEN,
    )


def test_newest_install_key_still_replaces_an_older_one(tmp_path: Path) -> None:
    db, real = _seed(tmp_path)
    newer = credentials.register_local_byok_credential(
        "openrouter", "placeholder-key", model="m/newer", db_path=db
    )
    assert (
        credentials.resolve_local_byok_credential_ref("openrouter", db_path=db) == newer
    )
    assert credentials.resolve_local_byok_credential_models(
        "openrouter", db_path=db
    ) == ("m/newer",)
    assert real != newer


def test_a_host_holding_only_a_tenant_row_still_resolves_it(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    conn = credentials.open_local_credentials(db)
    conn.execute(
        f"INSERT INTO {credentials.LOCAL_CREDENTIAL_TABLE} "
        "(secret_ref, provider, secret_value) VALUES (?, ?, ?)",
        (FIXTURE_REF, "openrouter", "placeholder-key"),
    )
    conn.commit()
    conn.close()
    assert (
        credentials.resolve_local_byok_credential_ref("openrouter", db_path=db)
        == FIXTURE_REF
    )


def _seed_real_ref(rows: list[tuple[object, ...]]) -> object:
    return next(r[0] for r in rows if str(r[0]).startswith("cred_localinstall_"))


def test_resolving_changes_no_stored_key(tmp_path: Path) -> None:
    """AC4: the readers only read; every stored row is the same before and after."""
    db, _ = _seed(tmp_path)

    def rows() -> list[tuple[object, ...]]:
        conn = sqlite3.connect(db)
        try:
            return conn.execute(
                f"SELECT * FROM {credentials.LOCAL_CREDENTIAL_TABLE} ORDER BY secret_ref"
            ).fetchall()
        finally:
            conn.close()

    before = rows()
    assert credentials.resolve_local_byok_credential_ref(
        "openrouter", db_path=db
    ) == _seed_real_ref(before)
    credentials.resolve_local_byok_credential_ref("openrouter", db_path=db)
    credentials.resolve_local_byok_credential_models("openrouter", db_path=db)
    credentials.resolve_local_byok_credential_plan("openrouter", db_path=db)
    assert rows() == before
