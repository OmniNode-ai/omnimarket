# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Kept-off tickets give no fact, and an unread record derives no line (OMN-28116)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import (
    handler_floor_backfill,
    handler_open_change_backfill,
)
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
from tests.nodes.node_lane_fill_tick_effect import (
    test_open_change_lines_omn28003 as open_change_lines,
)
from tests.nodes.node_lane_fill_tick_effect import (
    test_unworked_repair_lines_omn28126 as unworked_lines,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue

pytestmark = pytest.mark.unit

# The fixture of a clone with an origin/dev.
home = open_change_lines.home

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


@pytest.mark.parametrize("source", ["red change", "unworked notice"])
@pytest.mark.parametrize("record", ["listed", "unread", "empty"])
def test_an_open_change_of_a_kept_ticket_gives_no_line(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    record: str,
) -> None:
    """Both sources of the open-change step obey the record; the other ticket keeps its line (``main``, as the CronJob)."""

    def _read(*args: Any, **kwargs: Any) -> ModelFloorKeptOff:
        assert args[0] == handler_floor_backfill.KEPT_OFF_OVERLAY
        if record == "unread":
            raise NodeOverlayError("store down")
        kept = {"OMN-9001": "held back"} if record == "listed" else {}
        return ModelFloorKeptOff(tickets=kept)

    for reader in (handler_floor_backfill, handler_open_change_backfill):
        monkeypatch.setattr(reader, "load_store_setting", _read)
    notice = source == "unworked notice"
    heads = [open_change_lines._head(home, f"OMN-900{n}", n + 1) for n in (1, 2)]
    # Read "pending", the open-change source passes it over: only the notice names it.
    changes = dict(
        open_change_lines._change(
            n, head, ticket=f"OMN-900{n}", cls="pending" if notice else "red"
        )
        for n, head in enumerate(heads, start=1)
    )
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps({"operator": "op-login", "prs": changes}), encoding="utf-8"
    )
    lab = unworked_lines._NoticeLab(tmp_path, [_issue(9001), _issue(9002)], running=30)
    lab.environ = {
        "OMNI_HOME": str(home),
        "ONEX_PR_WATCHER_STATE": str(watcher),
        "ONEX_UMBRELLA_TICKETS": "OMN-17427",
    }
    if notice:
        lab.notices = tuple(
            unworked_lines._notice(f"omnimarket#{n}", head)
            for n, head in enumerate(heads, start=1)
        )
    assert lab.run() == 0
    lanes = [f"q-pr-omnimarket-{n}-{head[:8]}" for n, head in enumerate(heads, 1)]
    wanted = {"listed": lanes[1:], "unread": [], "empty": lanes}[record]
    floor = lab.kept()["floor"]
    assert sorted(lab.lanes()) == wanted, floor
    counted = {k: v for k, v in floor["skipped"].items() if "kept-off" in k}
    name = "open-unworked-kept-off" if notice else "open-kept-off"
    assert (
        counted
        == {
            "listed": {name: 1},
            "unread": {},
            "empty": {},
        }[record]
    )
    assert any("store down" in line for line in floor["unread"]) is (record == "unread")
