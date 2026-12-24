# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden and error chain tests for the projection read node via the host overlay (OMN-23994).

Each test drives only ``HandlerProjectionRead.handle`` with a ``topic_map`` and
closes the handler, resolving the binding through the per-host row of the
``node_projection_read_effect`` overlay under ``ONEX_SKILL_OVERLAY_ROOTS``.
Every test name contains "host_overlay" so ``-k host_overlay`` selects them.
"""

from __future__ import annotations

import socket
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.models import (
    ModelProjectionReadRequest,
)
from omnimarket.projection.discovery import parse_order_by_clauses
from omnimarket.projection.models import ProjectionTableConfig

_RUNTIME_ENV = "OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY"
_READ_ENV = "OMNIMARKET_PROJECTION_READ_BINDING_OVERLAY"
_ONEX_SKILL_OVERLAY_ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
_ANALYTICS_DB_URL = "OMNIDASH_ANALYTICS_DB_URL"

_DECISIONS = "onex.snapshot.projection.delegation.decisions.v1"
_TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
_COLUMNS = ("correlation_id", "tenant_id", "written_at", "cost_usd")


def _cfg() -> ProjectionTableConfig:
    return ProjectionTableConfig(
        topic=_DECISIONS,
        table="delegation_events",
        schema_name="public",
        relation_schema="public",
        columns=_COLUMNS,
        order_by="written_at DESC",
        order_by_spec=parse_order_by_clauses("written_at DESC", _COLUMNS),
        freshness_column="written_at",
        cursor_column="written_at",
        limit=500,
        bus_backed=True,
        key_columns=("correlation_id",),
        tenant_column="tenant_id",
    )


def _store(path: Path, rows: int) -> Path:
    """A SQLite store holding ``rows`` decisions for the tenant."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE delegation_events (correlation_id TEXT NOT NULL UNIQUE, "
            "tenant_id TEXT, written_at TEXT, cost_usd REAL)"
        )
        for i in range(rows):
            conn.execute(
                "INSERT INTO delegation_events VALUES (?, ?, ?, ?)",
                (
                    f"20159400-0000-4000-8000-{i:012d}",
                    _TENANT,
                    "2024-01-01T00:00:00Z",
                    1.0,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def _write_host_overlay(
    tmp_path: Path,
    root_name: str,
    host: str,
    database_url_secret_ref: str,
) -> Path:
    """Write a node overlay file with a single binding row for the given host."""
    overlay_dir = tmp_path / root_name / "node_projection_read_effect"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    overlay_file = overlay_dir / "overlay.yaml"
    data = {
        "schema_version": "projection_read_binding.v1",
        "bindings": [
            {
                "host": host,
                "kafka_bootstrap_servers": "kafka:9092",
                "kafka_consumer_group": "consumer-group",
                "database_url_secret_ref": database_url_secret_ref,
            }
        ],
    }
    overlay_file.write_text(yaml.safe_dump(data))
    return overlay_file


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete overlay-related env vars and refuse psycopg2 connections."""
    monkeypatch.delenv(_READ_ENV, raising=False)
    monkeypatch.delenv(_RUNTIME_ENV, raising=False)
    monkeypatch.delenv(_ONEX_SKILL_OVERLAY_ROOTS, raising=False)
    monkeypatch.delenv(_ANALYTICS_DB_URL, raising=False)
    monkeypatch.delenv("HOST_OVERLAY_TEST_DSN", raising=False)
    monkeypatch.delenv("UNSET_DSN_VAR", raising=False)

    import psycopg2

    def _refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected Postgres connection: {args!r}")

    monkeypatch.setattr(psycopg2, "connect", _refuse)


def _set_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: f"{host}.local.example")


def _set_overlay_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root_name: str
) -> None:
    monkeypatch.setenv(_ONEX_SKILL_OVERLAY_ROOTS, str(tmp_path / root_name))


def _set_dsn_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    dsn = f"sqlite:///{tmp_path / 'store.db'}"
    monkeypatch.setenv("HOST_OVERLAY_TEST_DSN", dsn)
    return dsn


async def _read_rows(**request: Any) -> Any:
    handler = HandlerProjectionRead(topic_map={_DECISIONS: _cfg()})
    try:
        return await handler.handle(ModelProjectionReadRequest(**request))
    finally:
        await handler.close()


async def test_host_overlay_golden_reads_three_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row for this host with an env:-referenced sqlite DSN reads 3 rows."""
    host = "testhost"
    _set_host(monkeypatch, host)
    _set_overlay_roots(monkeypatch, tmp_path, "root1")
    _write_host_overlay(tmp_path, "root1", host, "env:HOST_OVERLAY_TEST_DSN")
    _set_dsn_env(monkeypatch, tmp_path)
    _store(tmp_path / "store.db", 3)

    result = await _read_rows(topic=_DECISIONS, tenant_id=_TENANT, limit=10)
    assert result.ok is True
    assert result.row_count == 3
    assert len(result.rows) == 3


async def test_host_overlay_no_row_for_host_is_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host with no row is refused, even though the store holds rows."""
    _set_host(monkeypatch, "unknownhost")
    _set_overlay_roots(monkeypatch, tmp_path, "root1")
    _write_host_overlay(tmp_path, "root1", "otherhost", "env:HOST_OVERLAY_TEST_DSN")
    _set_dsn_env(monkeypatch, tmp_path)
    _store(tmp_path / "store.db", 3)

    result = await _read_rows(topic=_DECISIONS, tenant_id=_TENANT, limit=10)
    assert result.ok is False
    assert result.error == "projection_binding_unconfigured"
    assert result.rows == []


async def test_host_overlay_non_mapping_overlay_is_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An overlay file that is a YAML list, not a mapping, is invalid."""
    _set_host(monkeypatch, "testhost")
    _set_overlay_roots(monkeypatch, tmp_path, "root1")
    overlay_dir = tmp_path / "root1" / "node_projection_read_effect"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    (overlay_dir / "overlay.yaml").write_text("- just a list\n- not a mapping\n")
    _set_dsn_env(monkeypatch, tmp_path)
    _store(tmp_path / "store.db", 3)

    result = await _read_rows(topic=_DECISIONS, tenant_id=_TENANT, limit=10)
    assert result.ok is False
    assert result.error == "projection_binding_invalid"
    assert result.rows == []


async def test_host_overlay_unset_env_reference_is_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row whose env: database reference is unset is unconfigured."""
    host = "testhost"
    _set_host(monkeypatch, host)
    _set_overlay_roots(monkeypatch, tmp_path, "root1")
    _write_host_overlay(tmp_path, "root1", host, "env:UNSET_DSN_VAR")
    _store(tmp_path / "store.db", 3)

    result = await _read_rows(topic=_DECISIONS, tenant_id=_TENANT, limit=10)
    assert result.ok is False
    assert result.error == "projection_binding_unconfigured"
    assert result.rows == []
