# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27720 AC10: ``queue-load`` takes no line of a held ticket unless its name carries the allowed prefix."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_load_doubled_label import (
    _line,
    _load,
    _queue,
)

pytestmark = pytest.mark.unit

OVERLAY = "lane_queue_hold_list"
ENTRY = {
    "ticket": "OMN-9001",
    "lane_prefix": "q-driver-",
    "reason": "one driver holds it",
    "end_condition": "the driver ends its run",
}


def _declare(
    monkeypatch: pytest.MonkeyPatch, *holds: dict[str, str]
) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    if holds:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": OVERLAY,
                    "document": {"holds": list(holds)},
                    "loaded_at": "2026-12-26T00:00:00+00:00",
                }
            )
        )
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )
    return store


def test_queue_hold_list_door_refuses_a_held_ticket_and_names_the_entry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _declare(monkeypatch, ENTRY)
    queue_store = InMemoryFloorStateStore()
    _load(
        tmp_path,
        queue_store,
        {},
        _line("q-hand-9001", 9001),
        _line("q-driver-9001", 9001),
        _line("q-hand-9002", 9002),
    )
    queue = _queue(queue_store)
    assert queue.document("q-hand-9001") is None
    assert queue.document("q-driver-9001") is not None
    assert queue.document("q-hand-9002") is not None
    answer = json.loads(capsys.readouterr().out)
    [refused] = answer["refused"]
    assert refused["lane"] == "q-hand-9001"
    for said in ENTRY.values():
        assert said in refused["reason"]


def test_queue_hold_list_door_reads_every_entry_of_the_list(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    second = {**ENTRY, "ticket": "OMN-9002", "lane_prefix": "q-other-"}
    _declare(monkeypatch, ENTRY, second)
    queue_store = InMemoryFloorStateStore()
    _load(
        tmp_path,
        queue_store,
        {},
        _line("q-hand-9001", 9001),
        _line("q-hand-9002", 9002),
    )
    queue = _queue(queue_store)
    assert queue.document("q-hand-9001") is None
    assert queue.document("q-hand-9002") is None
    answer = json.loads(capsys.readouterr().out)
    reasons = {refused["lane"]: refused["reason"] for refused in answer["refused"]}
    assert set(reasons) == {"q-hand-9001", "q-hand-9002"}
    for said in second.values():
        assert said in reasons["q-hand-9002"]


def test_queue_hold_list_door_takes_every_line_with_no_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _declare(monkeypatch)
    queue_store = InMemoryFloorStateStore()
    _load(tmp_path, queue_store, {}, _line("q-hand-9001", 9001))
    assert _queue(queue_store).document("q-hand-9001") is not None


def test_queue_hold_list_door_stores_nothing_when_the_store_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _declare(monkeypatch, ENTRY)

    def down(*_: object, **__: object) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(customer_path_settings, "read_store_record", down)
    assert store is not None
    queue_store = InMemoryFloorStateStore()
    assert _load(tmp_path, queue_store, {}, _line("q-hand-9002", 9002)) != 0
    assert _queue(queue_store).document("q-hand-9002") is None
    assert "queue hold list unread" in "".join(capsys.readouterr())
