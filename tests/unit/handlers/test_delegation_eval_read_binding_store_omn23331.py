# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection read binding names its DSN variable from the settings store, and a miss names the one key (OMN-23331).

Exemplar followed: tests/unit/handlers/test_node_overlay_reader_store_omn24052.py (a fake ProtocolOverlayStore).
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.handlers import delegation_eval_read_binding as binding
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_delegation_events_defect_scan_effect.adapters.projection_events_source import (
    ProjectionDefectEventSource,
    ProjectionReaderUnconfiguredError,
)

pytestmark = pytest.mark.unit

KEY = "delegation_eval_sources.read_dsn_env"


class _FakeStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return self.record


class _Adapter:
    def __init__(self, dsn: str, tenant_id: str | None = None) -> None:
        self.dsn = dsn


def test_delegation_events_defect_scan_binding_reads_the_dsn_variable_name_from_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(binding, "PostgresReadDatabaseAdapter", _Adapter)
    store = _FakeStore({"document": {"read_dsn_env": "SCAN_DSN"}})
    env = {"SCAN_DSN": "postgresql://x/y", "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    reader = binding.build_tenant_row_query(None, env, store=store)
    assert reader.dsn == "postgresql://x/y"  # type: ignore[attr-defined]


def test_delegation_events_defect_scan_binding_refusal_names_the_one_store_key(
    tmp_path: Any,
) -> None:
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    with pytest.raises(NodeOverlayError) as raised:
        binding.build_tenant_row_query(None, env, store=_FakeStore(None))
    assert KEY in str(raised.value)


def test_delegation_events_defect_scan_unconfigured_reason_carries_the_key() -> None:
    def open_reader() -> Any:
        raise ProjectionReaderUnconfiguredError(KEY)

    from datetime import UTC, datetime

    source = ProjectionDefectEventSource(open_reader, 10, lambda: datetime.now(UTC))
    assert source.read(86400).error == f"rows-read-projection-unconfigured:{KEY}"
