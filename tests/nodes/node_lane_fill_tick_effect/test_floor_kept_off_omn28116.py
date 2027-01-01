# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Kept-off tickets give no fact, and an unread record derives no line (OMN-28116)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import handler_floor_backfill
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_floor_backfill import (
    HandlerFloorBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorKeptOff,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
    ModelSiteRepo,
)

pytestmark = pytest.mark.unit

SITE = "omnimarket@dev:src/omnimarket/__init__.py"


def issue(tid: str, updated: str) -> dict[str, Any]:
    return {
        "id": tid,
        "title": f"title {tid}",
        "status": "Backlog",
        "statusType": "unstarted",
        "updatedAt": updated,
        "description": f"fix-site: {SITE}\n\n- [ ] AC1: the change does its thing -- falsifier: pytest",
    }


def request(
    issues: list[dict[str, Any]],
    kept_off: ModelFloorKeptOff | None = None,
    count: int = 0,
) -> ModelFloorPlanRequest:
    return ModelFloorPlanRequest(
        reading=ModelFloorBackfillRequest(count=count, floor=1, pending=0),
        alarm_after_passes=99,
        snapshot=ModelFloorSnapshot(
            operator="op", read_at="2026-01-01T00:00:00Z", issues=tuple(issues)
        ),
        repos=(
            ModelSiteRepo(
                repo="omnimarket",
                base="dev",
                tree=frozenset({"src/omnimarket/__init__.py"}),
            ),
        ),
        kept_off=kept_off,
    )


def test_kept_ticket_gives_no_fact_and_others_keep_order() -> None:
    plan = HandlerFloorBackfill().handle(
        request(
            [
                issue("OMN-1", "2026-01-03"),
                issue("OMN-2", "2026-01-02"),
                issue("OMN-3", "2026-01-01"),
            ],
            kept_off=ModelFloorKeptOff(tickets={"OMN-2": "held back"}),
        )
    )
    assert plan.facts is not None
    assert [fact.id for fact in plan.facts.sprint_tickets] == ["OMN-1", "OMN-3"]
    assert plan.skipped == {"kept-off": 1}


def test_empty_record_keeps_nobody_off() -> None:
    plan = HandlerFloorBackfill().handle(
        request([issue("OMN-1", "2026-01-01")], kept_off=ModelFloorKeptOff())
    )
    assert plan.facts is not None
    assert [fact.id for fact in plan.facts.sprint_tickets] == ["OMN-1"]
    assert plan.skipped == {}


def test_unread_record_derives_no_line_and_counts_open_tickets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise(*args: Any, **kwargs: Any) -> Any:
        raise NodeOverlayError("store down")

    monkeypatch.setattr(handler_floor_backfill, "load_store_setting", _raise)
    closed = issue("OMN-9", "2026-01-04")
    closed["statusType"] = "completed"
    plan = HandlerFloorBackfill().handle(
        request([issue("OMN-1", "2026-01-02"), issue("OMN-2", "2026-01-01"), closed])
    )
    assert plan.facts is None
    assert plan.skipped == {"kept-off-unread": 1}
    assert plan.tickets_unread == 2
    assert plan.alarm_detail == ""


@pytest.mark.parametrize("unread", [False, True])
def test_the_alarm_under_the_floor_is_sent_with_and_without_the_record(
    monkeypatch: pytest.MonkeyPatch, unread: bool
) -> None:
    def _read(*args: Any, **kwargs: Any) -> ModelFloorKeptOff:
        if unread:
            raise NodeOverlayError("store down")
        return ModelFloorKeptOff()

    monkeypatch.setattr(handler_floor_backfill, "load_store_setting", _read)
    due = request([issue("OMN-1", "2026-01-01")]).model_copy(
        update={"alarm_after_passes": 1}
    )
    plan = HandlerFloorBackfill().handle(due)
    assert (plan.facts is None) is unread
    assert plan.alarm_detail.startswith("the lab fill ended 1 passes under its floor")


def test_store_not_asked_at_or_over_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def _spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return ModelFloorKeptOff()

    monkeypatch.setattr(handler_floor_backfill, "load_store_setting", _spy)
    plan = HandlerFloorBackfill().handle(
        request([issue("OMN-1", "2026-01-01")], count=1)
    )
    assert plan.passes_under == 0
    assert calls == []


@pytest.mark.parametrize("key", ["XYZ-1", "OMN-", "OMN-1\n", "omn-1", "OMN-1 "])
def test_bad_key_is_refused(key: str) -> None:
    with pytest.raises(ValidationError):
        ModelFloorKeptOff(tickets={key: "reason"})


@pytest.mark.parametrize("reason", ["", "  "])
def test_empty_reason_is_refused(reason: str) -> None:
    with pytest.raises(ValidationError):
        ModelFloorKeptOff(tickets={"OMN-1": reason})
