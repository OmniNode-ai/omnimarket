# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28330 AC3: an absent, unreadable or too old list, and a limit that could not be read, load no line and are named."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueuePlan,
)
from tests.unit.nodes.node_lab_fill_temporal_effect.owed_reading_seam import (
    NOW,
    Pass,
    SilentStore,
    listing,
    owed,
    settings_store,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-1")


def _check_nothing(run: Pass, answer: dict[str, Any], named: str) -> None:
    assert answer["stored_names"] == []
    assert any(named in why for why in answer["unread"]), answer["unread"]
    assert run.queue().rows() == {}


@pytest.mark.parametrize(
    ("publications", "named"),
    [
        ((), "list absent"),
        ((b"not json",), "list unreadable"),
        ((b'{"run_id": "r"}',), "list unreadable"),
        (
            listing(owed("OMN-9001", "AC1"), finished_at=NOW - timedelta(hours=2)),
            "list too old",
        ),
        (
            listing(owed("OMN-9001", "AC1", criterion_text="")),
            "entry unreadable",
        ),
    ],
)
def test_owed_list_unread_loads_no_line_and_is_named(
    tmp_path: pytest.TempPathFactory, publications: tuple[bytes, ...], named: str
) -> None:
    run = Pass(tmp_path, publications)

    _check_nothing(run, run.read(), named)


def test_owed_list_unread_when_the_topic_cannot_be_read(
    tmp_path: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Pass(tmp_path, ())

    def broken() -> tuple[bytes, ...]:
        raise TimeoutError("no answer")

    monkeypatch.setattr(run, "read_list", broken)

    _check_nothing(run, run.read(), "list unreadable: TimeoutError")


@pytest.mark.parametrize(
    "limits",
    [
        settings_store(None),
        SilentStore(),
        settings_store({"max_lines_per_pass": 3}),
        settings_store({"max_list_age_seconds": 3600}),
        settings_store({"max_lines_per_pass": 0, "max_list_age_seconds": 3600}),
    ],
)
def test_owed_list_unread_limit_loads_no_line_and_is_named(
    tmp_path: pytest.TempPathFactory, limits: InMemoryOverlayStore
) -> None:
    run = Pass(tmp_path, listing(owed("OMN-9001", "AC1")), limits=limits)

    _check_nothing(run, run.read(), "limit not read")
    assert run.reads == 0


def test_owed_list_unread_is_carried_in_the_plan_answer() -> None:
    plan = ModelLaneQueuePlan(
        placer="p",
        room=0,
        leased=0,
        pending=0,
        owed_readings_unread=("list absent: the topic holds none",),
    )

    assert "list absent" in plan.model_dump_json()
