# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer reads SEEN RUNNING from the floor_integration_rows projection, not from a ledger file or argv reader."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.models.floor_projection import ModelFloorProjectionReadOverlay
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    read_seen_running,
)

pytestmark = pytest.mark.unit


def _pub(number: int, title: str, state: str, as_of: str) -> bytes:
    row = {
        "key": f"omnimarket#{number}",
        "repository": "omnimarket",
        "number": number,
        "title": title,
        "state": state,
        "as_of": as_of,
    }
    return json.dumps({"row": row}).encode("utf-8")


NEW = "2026-12-09T20:00:00+00:00"


def _read(ticket_id: str, pubs: list[bytes] | None) -> tuple[str, ...]:
    return read_seen_running(
        ticket_id, pubs, now=datetime.fromisoformat(NEW), max_age_s=60
    )


def test_a_running_row_naming_the_ticket_is_a_reading() -> None:
    hits = _read(
        "OMN-26316",
        [
            _pub(1, "OMN-26316: wire the reader", "running", NEW),
            _pub(2, "OMN-26316: not yet", "not_running", NEW),
            _pub(3, "OMN-99: another ticket", "running", NEW),
        ],
    )
    assert hits == ("integration row omnimarket#1",)


def test_no_projection_read_leaves_the_ticket_open() -> None:
    """Failing control: a closer that read nothing as a reading would close tickets with no run seen."""
    assert _read("OMN-26316", None) == ()
    assert _read("OMN-26316", []) == ()


def test_a_ticket_id_that_is_a_prefix_of_another_is_not_a_reading() -> None:
    assert _read("OMN-263", [_pub(1, "OMN-26316: x", "running", NEW)]) == ()


@pytest.mark.parametrize(
    "setting", ["valid", "missing", "unavailable", "absent", "invalid"]
)
def test_closer_wires_the_declared_integration_limit_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "inmemory",
            "read_window_s": 1,
            "projections": {
                "integration" if setting == "valid" else "other": {
                    "topic": "example",
                    "max_age_s": 17,
                }
            },
        }
    )
    store = Mock(spec=ProtocolOverlayStore)
    store.read_current = AsyncMock(
        return_value={"document": overlay.model_dump(mode="json")}
    )
    if setting == "unavailable":
        store.read_current.side_effect = ConnectionError("unavailable")
    elif setting == "absent":
        store.read_current.return_value = None
    elif setting == "invalid":
        store.read_current.return_value = {"document": {"projections": {}}}
    monkeypatch.setattr(sources, "load_scope_overlay", lambda: None)
    reader = sources.live_sources_from_env(
        tmp_path, open_prs=Mock(), settings_store=store
    )
    store.read_current.assert_awaited_once_with("node_floor_projection_read_effect")
    assert reader.integration_max_age_s == (17 if setting == "valid" else None)
    read = Mock(return_value=[_pub(1, "OMN-1: proof", "running", NEW)])
    reader.integration_rows = read
    reader.clock = lambda: datetime.fromisoformat(NEW)
    assert reader._running_rows("OMN-1") == (
        ("integration row omnimarket#1",) if setting == "valid" else ()
    )
    assert read.call_count == int(setting == "valid")
