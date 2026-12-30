# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Schema, error and model-list helpers of the local BYOK credential store (OMN-21059).

Split out of ``local_byok_credential_adapter`` so that file, a baselined one, only shrinks.
The adapter re-exports every name here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

#: The one table this module adds to the existing local delegation database.
LOCAL_CREDENTIAL_TABLE = "local_inference_credentials"

#: OMN-21059: the ordered models a credential may serve, one row per position.
#: Position 0 is mirrored into the credential row's ``model`` column, so a
#: reader written before the list existed still sees the first model.
LOCAL_CREDENTIAL_MODEL_TABLE = "local_byok_credential_models"

LOCAL_CREDENTIAL_DDL = f"""
CREATE TABLE IF NOT EXISTS {LOCAL_CREDENTIAL_TABLE} (
    secret_ref     TEXT PRIMARY KEY,
    provider       TEXT NOT NULL,
    secret_value   TEXT NOT NULL,
    registered_at  TEXT NOT NULL DEFAULT (datetime('now')),
    plan           TEXT,
    model          TEXT,
    model_chosen_by TEXT
)
"""

LOCAL_CREDENTIAL_MODEL_DDL = f"""
CREATE TABLE IF NOT EXISTS {LOCAL_CREDENTIAL_MODEL_TABLE} (
    secret_ref  TEXT NOT NULL REFERENCES {LOCAL_CREDENTIAL_TABLE}(secret_ref)
                ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    model       TEXT NOT NULL,
    chosen_by   TEXT,
    PRIMARY KEY (secret_ref, position)
)
"""


class LocalByokCredentialError(RuntimeError):
    """A local BYOK credential could not be registered or read.

    Deliberately distinct from ``SecretResolutionError``: a store that cannot
    be opened and a reference that has no value are different facts, and the
    second one is the customer's to fix while the first one is not.
    """


def normalize_credential_models(
    model: str | None, models: Sequence[str] | None
) -> tuple[str, ...]:
    """The ordered, stripped, duplicate-free models a caller asked to store."""
    if model is not None and models:
        raise LocalByokCredentialError(
            "pass either model or models, not both: models is the ordered list "
            "and model is its one-entry form"
        )
    raw = list(models) if models else ([model] if model else [])
    cleaned = [entry.strip() for entry in raw if entry and entry.strip()]
    if len(set(cleaned)) != len(cleaned):
        raise LocalByokCredentialError(
            "a model appears twice in the list; each model may be chosen once"
        )
    return tuple(cleaned)


def write_credential_models(
    conn: sqlite3.Connection,
    secret_ref: str,
    models: tuple[str, ...],
    chosen_by: str | None,
) -> None:
    """Replace ``secret_ref``'s ordered models and mirror position 0 on its row."""
    conn.execute(
        f"DELETE FROM {LOCAL_CREDENTIAL_MODEL_TABLE} WHERE secret_ref = ?",
        (secret_ref,),
    )
    conn.executemany(
        f"INSERT INTO {LOCAL_CREDENTIAL_MODEL_TABLE} "
        "(secret_ref, position, model, chosen_by) VALUES (?, ?, ?, ?)",
        [(secret_ref, index, entry, chosen_by) for index, entry in enumerate(models)],
    )
    conn.execute(
        f"UPDATE {LOCAL_CREDENTIAL_TABLE} SET model = ?, model_chosen_by = ? "
        "WHERE secret_ref = ?",
        (
            models[0] if models else None,
            chosen_by if models else None,
            secret_ref,
        ),
    )
