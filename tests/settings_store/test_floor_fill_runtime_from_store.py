# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor fill tick entry in store mode: both documents come through the injected store, and a closed store ends degraded (75)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_floor_fill_orchestrator import (
    runtime_floor_fill_orchestrator as runtime,
)

NOW = datetime(2026, 12, 11, 13, 0, tzinfo=UTC)


class _Memory(InMemoryOverlayStore):
    async def write_version(self, record: Any) -> bool:
        self._records[str(record["overlay_id"])] = dict(record)
        return True


async def _seeded(sent_window_minutes: int = 120) -> _Memory:
    store = _Memory()
    beat = NOW.isoformat()
    await store.write_version(
        {
            "overlay_id": "node_floor_fill_orchestrator",
            "heartbeat_at": beat,
            "document": {
                "floor_fill": {
                    "host_id": "host-a",
                    "sent_window_minutes": sent_window_minutes,
                }
            },
        }
    )
    await store.write_version(
        {
            "overlay_id": "lab_hosts",
            "heartbeat_at": beat,
            "document": {"hosts": [{"name": "host-a", "available": True}]},
        }
    )
    return store


async def test_floor_fill_runtime_from_store_reads_both_overlays() -> None:
    overlay = await runtime.overlay_from_store(
        await _seeded(), now=NOW, max_staleness_seconds=900.0
    )
    assert overlay["floor_fill"]["sent_window_minutes"] == 120
    assert runtime.lab_host_rows(overlay) == [("host-a", True)]


async def test_floor_fill_runtime_from_store_a_changed_value_is_the_next_reading() -> (
    None
):
    store = await _seeded()
    first = await runtime.overlay_from_store(
        store, now=NOW, max_staleness_seconds=900.0
    )
    await store.write_version(
        {
            "overlay_id": "node_floor_fill_orchestrator",
            "heartbeat_at": NOW.isoformat(),
            "document": {
                "floor_fill": {"host_id": "host-a", "sent_window_minutes": 45}
            },
        }
    )
    second = await runtime.overlay_from_store(
        store, now=NOW, max_staleness_seconds=900.0
    )
    assert (
        first["floor_fill"]["sent_window_minutes"],
        second["floor_fill"]["sent_window_minutes"],
    ) == (120, 45)


def test_floor_fill_runtime_from_store_a_closed_store_exits_75_degraded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _Closed(_Memory):
        async def read_current(self, overlay_id: str) -> Any:
            raise ConnectionRefusedError("closed port")

    monkeypatch.setattr(
        runtime, "resolve_declared_overlay_store", lambda _environ: _Closed()
    )
    code = runtime.main(["--overlay-from-store", "--this-host", "host-a", "tick"])
    out = capsys.readouterr().out
    assert code == 75
    assert out.startswith("UNKNOWN fill-state:store-unavailable:")
    assert "degraded" in out


def test_floor_fill_runtime_from_store_no_declared_store_refuses_without_a_fallback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        runtime, "resolve_declared_overlay_store", lambda _environ: None
    )
    code = runtime.main(["--overlay-from-store", "--this-host", "host-a", "tick"])
    assert code != 0
    assert "store-undeclared" in capsys.readouterr().out
