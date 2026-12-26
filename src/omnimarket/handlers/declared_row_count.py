# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared read-only claim row count for node_database_sweep."""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from omnimarket.projection.relation_domains import (
    NODES_DIR,
    iter_contract_relation_declarations,
)

_KEYS = ("table_owner", "table", "key_column", "database_url_secret_ref")


class DeclaredRowCountError(RuntimeError):
    """A declared claim row count cannot be read."""


def _required(block: Mapping[str, Any], key: str) -> str:
    value = block.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DeclaredRowCountError(f"claim_count_read.{key} is missing or blank")
    return value.strip()


def count_declared_rows(
    contract_path: Path,
    key_value: str,
    *,
    nodes_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
    connect: Callable[[str], Any] | None = None,
) -> int:
    """Count the rows holding ``key_value`` in the table ``contract_path`` declares.

    The contract's ``claim_count_read`` block names the owning node, table, key
    column and DSN secret ref; the schema is the owning node's ``db_io``
    declaration. Only ``count(*)`` is read, on a read-only session.
    """
    try:
        document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DeclaredRowCountError(
            f"claim_count_read contract unreadable: {type(exc).__name__}"
        ) from None
    if not isinstance(document, dict):
        raise DeclaredRowCountError("claim_count_read is missing")
    block = document.get("claim_count_read")
    if not isinstance(block, dict):
        raise DeclaredRowCountError("claim_count_read is missing")
    values = {key: _required(block, key) for key in _KEYS}
    matches = [
        d
        for d in iter_contract_relation_declarations(nodes_dir)
        if d.node == values["table_owner"] and d.relation == values["table"]
    ]
    if len(matches) != 1:
        raise DeclaredRowCountError(
            f"claim_count_read table {values['table_owner']}.{values['table']} has {len(matches)} declarations"
        )
    schema = matches[0].schema
    ref = values["database_url_secret_ref"]
    if not ref.startswith("env:"):
        raise DeclaredRowCountError(
            "claim_count_read.database_url_secret_ref must start with env:"
        )
    env_name = ref[4:]
    if not env_name:
        raise DeclaredRowCountError(
            "claim_count_read.database_url_secret_ref is missing an env name"
        )
    dsn = (os.environ if environ is None else environ).get(env_name, "")
    if not dsn:
        raise DeclaredRowCountError(
            f"claim_count_read secret {env_name} is empty or unset"
        )
    psycopg2 = importlib.import_module("psycopg2")
    sql = importlib.import_module("psycopg2.sql")
    if connect is None:
        connect = psycopg2.connect  # no-contract-check: projection boundary
    conn: Any = None
    try:
        conn = connect(dsn)
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT count(*) FROM {} WHERE {} = %s").format(
                    sql.Identifier(schema, values["table"]),
                    sql.Identifier(values["key_column"]),
                ),
                (key_value,),
            )
            return int(cur.fetchone()[0])
    except psycopg2.Error as exc:
        pgcode = getattr(exc, "pgcode", None)
        message = type(exc).__name__ + (f" ({pgcode})" if pgcode else "")
        raise DeclaredRowCountError(message) from None
    finally:
        if conn is not None:
            conn.close()


def count_sweep_claim_rows(key_value: str) -> int:
    """The count node_database_sweep's own contract declares."""
    contract_path = NODES_DIR / "node_database_sweep" / "contract.yaml"
    return count_declared_rows(contract_path, key_value)


__all__ = [
    "DeclaredRowCountError",
    "count_declared_rows",
    "count_sweep_claim_rows",
]
