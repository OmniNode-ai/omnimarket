# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Credential writes must assign versions even on an upgraded legacy store.

Every test here is built from the 2026-11-02 incident record, the fixture
``models_add_openai_compatible_traceback.json``. Each recorded frame's statement
must still be in its recorded function, the recorded exception must be what the
recorded statement raises on the recorded trigger, every legacy store reproduces
that trigger, and a write that raises the recorded exception again fails as the
incident coming back.
"""

from __future__ import annotations

import importlib
import inspect
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_projection_tenant_credentials.handlers import (
    handler_tenant_credentials_store,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    CREDENTIALS_TABLE,
    apply_credential_registered,
    apply_credential_revoked,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

TENANT = "walk-2026-11-02"
REF = f"cred_{TENANT}_openai_compatible_{'a' * 32}"
INCIDENT = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "onboarding_walk_2026_11_02"
    / "models_add_openai_compatible_traceback.json"
)


@pytest.fixture(autouse=True)
def catalog_only_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Route model writes increment the catalog version separately. Isolate the
    # credential row write here so its first and repeated versions are exact.
    monkeypatch.setattr(
        handler_tenant_credentials_store,
        "registered_endpoint_backend",
        lambda *_args, **_kwargs: None,
    )


def _incident() -> dict[str, Any]:
    record: dict[str, Any] = json.loads(INCIDENT.read_text(encoding="utf-8"))
    return record


def _sources_named(module_file: str, function: str) -> list[str]:
    """The source of each function or method named ``function`` in that module."""
    module = importlib.import_module(module_file.removesuffix(".py").replace("/", "."))
    owners: list[object] = [module]
    owners.extend(
        member
        for member in vars(module).values()
        if inspect.isclass(member) and member.__module__ == module.__name__
    )
    return [
        inspect.getsource(vars(owner)[function])
        for owner in owners
        if function in vars(owner)
    ]


def _recorded_crash() -> dict[str, str]:
    """The incident's exception, once the record is checked against today's code.

    Recorded line numbers move with later edits (stores.py line 260 then, line
    315 at OMN-22182's merge), so each frame is matched by its statement inside
    its function, never by its line.
    """
    incident = _incident()
    for frame in incident["frames"]:
        sources = _sources_named(frame["file"], frame["function"])
        assert any(frame["code"] in source for source in sources), (
            f"{frame['file']}: {frame['function']} no longer runs {frame['code']!r}"
        )
    # The recorded trigger: RETURNING version yields (None,), and the recorded
    # statement converts that row with int(written[0]).
    written: tuple[Any, ...] = (None,)
    with pytest.raises(TypeError) as raised:
        int(written[0])
    exception: dict[str, str] = incident["exception"]
    assert (type(raised.value).__name__, str(raised.value)) == (
        exception["type"],
        exception["message"],
    )
    return exception


@contextmanager
def _not_the_incident() -> Iterator[None]:
    """Fail as the 2026-11-02 crash if the write raises the recorded exception."""
    crash = _recorded_crash()
    try:
        yield
    except Exception as error:
        if (type(error).__name__, str(error)) == (crash["type"], crash["message"]):
            pytest.fail(
                f"the 2026-11-02 crash is back: {crash['type']}: {crash['message']}"
            )
        raise


def _old_store(path: Path) -> SqliteDatabaseAdapter:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE tenant_inference_credentials ("
            "api_key_ref TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT, "
            "provider TEXT, created_at TEXT NOT NULL, revoked_at TEXT)"
        )
    db = SqliteDatabaseAdapter(path)
    _assert_recorded_trigger(db)
    return db


def _assert_recorded_trigger(db: SqliteDatabaseAdapter) -> None:
    """The store has the recorded trigger: an insert without a version gets NULL."""
    # Open through the adapter first, so the version column it adds is there.
    assert db.query(CREDENTIALS_TABLE, {"api_key_ref": REF}) == []
    conn = sqlite3.connect(db.db_path)
    try:
        returned = conn.execute(
            "INSERT INTO tenant_inference_credentials "
            "(api_key_ref, tenant_id, created_at) "
            "VALUES ('trigger-check', ?, '2026-11-02') RETURNING version",
            (TENANT,),
        ).fetchone()
    finally:
        conn.rollback()
        conn.close()
    assert returned == (None,), _incident()["aligned_run_finding"]["trigger"]


def _insert_null_version(db: SqliteDatabaseAdapter) -> None:
    # Open through the adapter first so its one-time backfill has already run.
    assert db.query(CREDENTIALS_TABLE, {"api_key_ref": REF}) == []
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "INSERT INTO tenant_inference_credentials "
            "(api_key_ref, tenant_id, name, provider, created_at, version) "
            "VALUES (?, ?, 'legacy', 'openai_compatible', '2026-11-02', NULL)",
            (REF, TENANT),
        )


def _register(db: SqliteDatabaseAdapter) -> None:
    with _not_the_incident():
        assert apply_credential_registered(
            {
                "tenant_id": TENANT,
                "provider": "openai_compatible",
                "name": "walk-endpoint",
                "api_key_ref": REF,
                "models": ["walk-model"],
            },
            db,
        )


def _revoke(db: SqliteDatabaseAdapter) -> None:
    with _not_the_incident():
        assert apply_credential_revoked({"tenant_id": TENANT, "api_key_ref": REF}, db)


def _version(db: SqliteDatabaseAdapter) -> object:
    rows = db.query(CREDENTIALS_TABLE, {"api_key_ref": REF})
    assert len(rows) == 1
    return rows[0]["version"]


def test_walk_2026_11_02_traceback_identifies_null_version_crash() -> None:
    crash = _recorded_crash()
    assert crash["type"] == "TypeError"
    last_frame = _incident()["frames"][-1]
    assert last_frame["function"] == "write_credential_row"
    assert last_frame["file"].endswith("node_projection_tenant_credentials/stores.py")


@pytest.mark.parametrize("existing_null_version", [False, True])
def test_walk_2026_11_02_legacy_store_register_assigns_version(
    tmp_path: Path, existing_null_version: bool
) -> None:
    db = _old_store(tmp_path / "delegation.sqlite")
    if existing_null_version:
        _insert_null_version(db)

    _register(db)
    assert _version(db) == 1
    _register(db)
    assert _version(db) == 2


@pytest.mark.parametrize("existing_null_version", [False, True])
def test_walk_2026_11_02_legacy_store_revoke_assigns_version(
    tmp_path: Path, existing_null_version: bool
) -> None:
    db = _old_store(tmp_path / "delegation.sqlite")
    if existing_null_version:
        _insert_null_version(db)

    _revoke(db)
    assert _version(db) == 1
    assert db.query(CREDENTIALS_TABLE, {"api_key_ref": REF})[0]["revoked_at"]
    _revoke(db)
    assert _version(db) == 2


def test_walk_2026_11_02_fresh_store_register_versions_are_unchanged(
    tmp_path: Path,
) -> None:
    path = tmp_path / "delegation.sqlite"
    assert not path.exists()
    db = SqliteDatabaseAdapter(path)

    _register(db)
    assert _version(db) == 1
    _register(db)
    assert _version(db) == 2
