# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill's ticket feed order: the protocol, then the snapshot file; both refused is TICKET-FEED-UNREAD (OMN-26762)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import lab_fill_ticket_source as feed_source
from omnimarket.models.overlay_documents.model_lab_fill_ticket_feed_overlay import (
    ModelLabFillTicketFeedOverlay,
)
from omnimarket.nodes.node_idle_slot_fill_effect.handlers.handler_idle_slot_fill import (
    read_generated,
)
from omnimarket.nodes.node_idle_slot_fill_effect.models.model_idle_slot_fill import (
    ModelBacklogSources,
)

NOW = "2026-12-13T03:00:00Z"


def _issue(ident: str) -> dict[str, Any]:
    return {
        "id": ident,
        "title": f"title {ident}",
        "status": "Todo",
        "statusType": "unstarted",
        "assignee": "u1",
        "labels": ["launch"],
    }


def _sources(tickets: Any, snapshot: Path | None) -> ModelBacklogSources:
    return ModelBacklogSources(
        tickets=tickets,
        linear_snapshot=snapshot,
        ledger_tickets=lambda: (set(), {}),
    )


def _snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "linear-2026-12-13.json"
    path.write_text(
        json.dumps({"operator": "u1", "issues": [_issue("OMN-2")]}), encoding="utf-8"
    )
    return path


def _refuse() -> tuple[str, list[dict[str, Any]]]:
    raise RuntimeError("page limit exceeded")


def test_the_protocol_is_read_first_and_the_snapshot_file_is_left_alone(
    tmp_path: Path,
) -> None:
    sources = _sources(lambda: ("u1", [_issue("OMN-1")]), _snapshot(tmp_path))
    _items, line = read_generated(sources, None, {}, NOW)
    assert "feed=protocol" in line
    assert "TICKET-FEED-UNREAD" not in line


def test_a_refused_protocol_falls_to_the_snapshot_file(tmp_path: Path) -> None:
    _items, line = read_generated(_sources(_refuse, _snapshot(tmp_path)), None, {}, NOW)
    assert "feed=snapshot" in line
    assert "TICKET-FEED-UNREAD" not in line


def test_both_refused_is_a_typed_unread_line_never_queue_empty(tmp_path: Path) -> None:
    sources = _sources(_refuse, tmp_path / "linear-2026-12-13.json")
    items, line = read_generated(sources, None, {}, NOW)
    assert items == []
    assert "TICKET-FEED-UNREAD" in line
    assert "protocol: page limit exceeded" in line
    assert "snapshot: linear-2026-12-13.json is absent" in line
    assert "QUEUE-EMPTY" not in line


def test_the_adapter_name_is_read_from_the_settings_store_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def store_names_in_memory(
        overlay_id: str, model: type, *args: object, **kw: object
    ) -> ModelLabFillTicketFeedOverlay:
        assert overlay_id == "node_lab_fill_ticket_feed"
        assert kw["files"] is False  # no overlay file is opened
        return ModelLabFillTicketFeedOverlay(adapter="in_memory")

    monkeypatch.setattr(feed_source, "load_structured_overlay", store_names_in_memory)
    assert feed_source.ticket_adapter_name({}) == "in_memory"


def test_a_store_with_no_record_leaves_the_linear_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def store_has_no_record(
        overlay_id: str, model: type, *args: object, **kw: object
    ) -> object:
        return kw["default"]

    monkeypatch.setattr(feed_source, "load_structured_overlay", store_has_no_record)
    assert feed_source.ticket_adapter_name({}) == "linear"
