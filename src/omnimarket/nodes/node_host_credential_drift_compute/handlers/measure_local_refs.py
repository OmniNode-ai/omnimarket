# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the ``cred_localinstall_`` reference names a host's delegation database holds (OMN-21148)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.inference.local_byok_credential_adapter import (
    LOCAL_CREDENTIAL_TABLE,
    LOCAL_INSTALL_TENANT_ID,
    open_local_credentials,
)
from omnimarket.projection.sqlite_database import default_evidence_db_path


def local_install_credential_refs(*, db_path: Path | None = None) -> tuple[str, ...]:
    """Return the ``cred_localinstall_`` reference NAMES held in the local database, sorted (OMN-21148).

    Names only, never a value: the host credential drift read compares them with what the
    settings store declares.
    """
    resolved_path = db_path if db_path is not None else default_evidence_db_path()
    if not resolved_path.is_file():
        return ()
    conn = open_local_credentials(resolved_path)
    try:
        rows = conn.execute(
            f"SELECT secret_ref FROM {LOCAL_CREDENTIAL_TABLE} "
            "WHERE secret_ref LIKE ? ESCAPE '\\' ORDER BY secret_ref",
            (f"cred\\_{LOCAL_INSTALL_TENANT_ID}\\_%",),
        ).fetchall()
    finally:
        conn.close()
    return tuple(str(row["secret_ref"]) for row in rows)
