# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared read-only table sizes for node_database_sweep (OMN-28618).

The sibling of ``declared_row_count``: the node's contract names each database
by a DSN secret ref, and only the system catalog is read, on a read-only
session. A database with no address is answered with a named alarm, never with
an empty table list that reads as a small database.
"""

from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.projection.relation_domains import NODES_DIR

_log = logging.getLogger(__name__)

SizeConnect = Callable[[str], Any]

UNBOUND_ALARM = "database-sweep-database-unbound"

_CONTRACT_PATH = NODES_DIR / "node_database_sweep" / "contract.yaml"

# table = heap with its maps; overflow = the TOAST relation with its index;
# the three add up to pg_total_relation_size.
_SIZES_SQL = """
SELECT n.nspname,
       c.relname,
       pg_table_size(c.oid)
         - COALESCE(pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0),
       pg_indexes_size(c.oid),
       COALESCE(pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0)
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind IN ('r', 'm')
   AND n.nspname NOT IN ('pg_catalog', 'information_schema')
   AND n.nspname NOT LIKE 'pg_toast%'
 ORDER BY pg_total_relation_size(c.oid) DESC
"""


class ModelTableSize(BaseModel):
    """Bytes held by one table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_name: str
    table_name: str
    table_bytes: int
    index_bytes: int
    overflow_bytes: int
    total_bytes: int


class ModelDatabaseSizes(BaseModel):
    """The sizes read of one declared database, or why it was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: str
    tables: list[ModelTableSize] = Field(default_factory=list)
    alarm: str = ""
    error: str = ""


def _declaration(contract_path: Path) -> Mapping[str, Any]:
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    block: Mapping[str, Any] = document["table_size_read"]
    return block


def table_size_interval_seconds(contract_path: Path = _CONTRACT_PATH) -> int:
    """The seconds between two scheduled size reads, as the contract declares."""
    return int(_declaration(contract_path)["run_interval_seconds"])


def _read_one(name: str, dsn: str, connect: SizeConnect) -> ModelDatabaseSizes:
    psycopg2 = importlib.import_module("psycopg2")
    conn: Any = None
    try:
        conn = connect(dsn)
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute(_SIZES_SQL)
            rows = cur.fetchall()
    except psycopg2.Error as exc:
        # The message can carry the address, so only the class and code leave.
        code = getattr(exc, "pgcode", None)
        error = type(exc).__name__ + (f" ({code})" if code else "")
        _log.error("table sizes of %s not read: %s", name, error)
        return ModelDatabaseSizes(database=name, error=error)
    finally:
        if conn is not None:
            conn.close()
    return ModelDatabaseSizes(
        database=name,
        tables=[
            ModelTableSize(
                schema_name=schema,
                table_name=table,
                table_bytes=int(table_bytes),
                index_bytes=int(index_bytes),
                overflow_bytes=int(overflow_bytes),
                total_bytes=int(table_bytes) + int(index_bytes) + int(overflow_bytes),
            )
            for schema, table, table_bytes, index_bytes, overflow_bytes in rows
        ],
    )


def read_declared_table_sizes(
    contract_path: Path = _CONTRACT_PATH,
    *,
    environ: Mapping[str, str] | None = None,
    connect: SizeConnect | None = None,
) -> list[ModelDatabaseSizes]:
    """Read the sizes of every database the contract's ``table_size_read`` names."""
    env = os.environ if environ is None else environ
    if connect is None:
        connect = importlib.import_module(
            "psycopg2"
        ).connect  # no-contract-check: projection boundary
    results: list[ModelDatabaseSizes] = []
    for entry in _declaration(contract_path)["databases"]:
        name = str(entry["name"])
        ref = str(entry["database_url_secret_ref"])
        dsn = env.get(ref.removeprefix("env:"), "").strip()
        if not ref.startswith("env:") or not dsn or dsn.startswith("$"):
            _log.error("ALARM %s: %s has no address (%s)", UNBOUND_ALARM, name, ref)
            results.append(ModelDatabaseSizes(database=name, alarm=UNBOUND_ALARM))
            continue
        results.append(_read_one(name, dsn, connect))
    return results


__all__ = [
    "UNBOUND_ALARM",
    "ModelDatabaseSizes",
    "ModelTableSize",
    "SizeConnect",
    "read_declared_table_sizes",
    "table_size_interval_seconds",
]
