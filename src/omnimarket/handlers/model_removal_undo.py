# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Undo one model or provider removal exactly (OMN-26620 AC27).

What a removal can change is read before it: each named provider's key, models
and test results, each named connection's rows, and the local routes, test and
first-choice files. After the removal the same is read again; undo writes the
first reading back only while the second still holds, so it never overwrites a
change made in between. Key values stay in memory and are never shown.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers import model_key_snapshot
from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.handlers.delegation_first_choice import first_choice_path
from omnimarket.inference import local_byok_credential_adapter as storage

_ROW = tuple[str, tuple[tuple[str, object], ...]]


@dataclass(frozen=True, repr=False)
class _Reading:
    providers: tuple[model_key_snapshot.ModelKeySnapshot, ...]
    rows: tuple[_ROW, ...]
    files: tuple[tuple[Path, str | None], ...]


@dataclass(repr=False)
class ModelRemovalSnapshot:
    names: tuple[str, ...]
    connection_ids: tuple[str, ...]
    before: _Reading
    after: _Reading | None = None


def _connection_rows(connection_ids: Sequence[str]) -> tuple[_ROW, ...]:
    path = storage.LocalByokCredentialStore().db_path
    if not connection_ids or not path.is_file():
        return ()
    found: list[_ROW] = []
    conn = connect_existing_for_read(path, row_factory=sqlite3.Row)
    try:
        for connection_id in connection_ids:
            for row in conn.execute(
                f"SELECT * FROM {storage.LOCAL_CREDENTIAL_TABLE} WHERE connection_id = ?",
                (connection_id,),
            ).fetchall():
                found.append((storage.LOCAL_CREDENTIAL_TABLE, tuple(dict(row).items())))
                found.extend(
                    (storage.LOCAL_CREDENTIAL_MODEL_TABLE, tuple(dict(m).items()))
                    for m in conn.execute(
                        f"SELECT * FROM {storage.LOCAL_CREDENTIAL_MODEL_TABLE} WHERE secret_ref = ? ORDER BY position",
                        (row["secret_ref"],),
                    )
                )
    finally:
        conn.close()
    return tuple(found)


def _files() -> tuple[tuple[Path, str | None], ...]:
    handler = model_keys.model_handler()
    paths = (
        handler.overrides_path(),
        storage.local_model_tests_path(),
        first_choice_path(),
    )
    return tuple(
        (path, path.read_text(encoding="utf-8") if path.is_file() else None)
        for path in paths
    )


def _read(names: Sequence[str], connection_ids: Sequence[str]) -> _Reading:
    handler = model_keys.model_handler()
    return _Reading(
        providers=tuple(model_key_snapshot.take(name, handler) for name in names),
        rows=_connection_rows(connection_ids),
        files=_files(),
    )


def take(names: Sequence[str], connection_ids: Sequence[str]) -> ModelRemovalSnapshot:
    """Read what removing from the hosted providers ``names`` and the named
    connections can change. Call it before the removal."""
    with model_keys.model_membership_lock():
        return ModelRemovalSnapshot(
            names=tuple(names),
            connection_ids=tuple(connection_ids),
            before=_read(names, connection_ids),
        )


def seal(snapshot: ModelRemovalSnapshot) -> None:
    """Read what the removal left. Call it right after the removal."""
    with model_keys.model_membership_lock():
        snapshot.after = _read(snapshot.names, snapshot.connection_ids)


def put_back(snapshot: ModelRemovalSnapshot) -> bool:
    """Write the first reading back. False, and nothing written, when the setup
    changed after the removal."""
    handler = model_keys.model_handler()
    store_path = storage.LocalByokCredentialStore().db_path
    with model_keys.model_membership_lock():
        if snapshot.after is None or snapshot.after != _read(
            snapshot.names, snapshot.connection_ids
        ):
            return False
        for before, after in zip(
            snapshot.before.providers, snapshot.after.providers, strict=True
        ):
            if before != after:
                model_key_snapshot.put_back(
                    before,
                    handler,
                    lambda changed: model_keys.fold_credential_events(
                        changed, store_path
                    ),
                )
        if snapshot.before.rows != snapshot.after.rows:
            conn = storage.open_local_credentials(store_path)
            try:
                # OMN-26620 AC119: a replaced row may hold a key; clear what it frees.
                conn.execute("PRAGMA secure_delete = ON")
                for table, row in snapshot.before.rows:
                    columns = ", ".join(name for name, _ in row)
                    marks = ", ".join("?" for _ in row)
                    conn.execute(
                        f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({marks})",
                        tuple(value for _, value in row),
                    )
                conn.commit()
            finally:
                conn.close()
        # Last: the stores above rewrite these as they go.
        for path, text in snapshot.before.files:
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(path.name + ".tmp")
                temporary.write_text(text, encoding="utf-8")
                temporary.replace(path)
    return True


__all__ = ["ModelRemovalSnapshot", "put_back", "seal", "take"]
