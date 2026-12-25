# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill holds settled, blocked and held tickets and sends in the declared class order (OMN-24520)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.handlers import lab_fill_ticket_source as feed_source
from omnimarket.nodes.node_idle_slot_fill_effect.handlers import (
    handler_idle_slot_fill as fill,
)
from omnimarket.nodes.node_idle_slot_fill_effect.handlers import (
    handler_ruling_recovery,
    ruling_history,
)
from omnimarket.nodes.node_idle_slot_fill_effect.models import (
    ModelBacklogSources,
    ModelFillPriorityOverlay,
    ModelLabFillRequest,
)
from tests.helpers.fake_ledger_rows import FakeLedgerRows
from tests.nodes.node_idle_slot_fill_effect.overlay_fixture import ENV

NOW = "2026-10-26T19:30:00Z"

SETTINGS: dict[str, Any] = {
    "rest_class": "rest",
    "class_order": ["wave-0", "process-speed"],
    "class_rows": {"OMN-3": "wave-0", "OMN-2": "process-speed"},
    "settled_outcomes": ["done", "handed-off", "skipped"],
    "settled_hold_hours": 24,
    "retry_outcomes": ["blocked", "partial"],
    "retry_hold_hours": 6,
    "hold_labels": ["on-hold"],
}


def _issue(ident: str, **over: Any) -> dict[str, Any]:
    return {
        "id": ident,
        "title": f"title {ident}",
        "status": "Todo",
        "statusType": "unstarted",
        "assignee": "u1",
        "labels": [],
        **over,
    }


def _terminal(ticket: str, outcome: str, at: str) -> str:
    return (
        f"{at} | TERMINAL | lane=fill-ticket-{ticket}-20261026T0000Z | "
        f"ticket={ticket} | outcome={outcome}"
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tickets: list[str],
    ledger: list[str] | None = None,
    issues: list[dict[str, Any]] | None = None,
    slots: int = 8,
    settings: dict[str, Any] | None = SETTINGS,
    ledger_error: str = "",
    feed_read: Any = None,
) -> tuple[list[str], fill.ModelLabFillResult]:
    roots = [ENV["ONEX_SKILL_OVERLAY_ROOTS"]]
    if settings is not None:
        overlay = tmp_path / "settings-root" / "fill_priority" / "overlay.yaml"
        overlay.parent.mkdir(parents=True)
        overlay.write_text(yaml.safe_dump(settings), encoding="utf-8")
        roots.insert(0, str(tmp_path / "settings-root"))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", os.pathsep.join(roots))
    monkeypatch.setenv("OMNI_LAB_FILL_GENERATE", "off")
    rows = FakeLedgerRows(ledger or [])
    if ledger_error:
        real = rows.rows

        def refuse(**kw: Any) -> Any:
            if "TERMINAL" in kw.get("kinds", ()):
                raise fill.LedgerReadError(ledger_error)
            return real(**kw)

        monkeypatch.setattr(rows, "rows", refuse)
    for module in (fill, ruling_history):
        monkeypatch.setattr(
            module, "SubprocessLedgerRowsReader", lambda _env, **_kw: FakeLedgerRows()
        )
    monkeypatch.setattr(
        handler_ruling_recovery,
        "read_check",
        lambda check: (
            list(check["model_ids"])
            if check["kind"] == "review-voters"
            else [{"project": "fixture", "service": "runtime"}]
        ),
    )
    sent: list[str] = []

    def send(argv: list[str]) -> tuple[bool, str]:
        match = re.search(r"fill-ticket-(OMN-\d+)-", " ".join(argv))
        assert match is not None, argv
        sent.append(match[1])
        return True, "sent"

    monkeypatch.setattr(fill, "_send", send)
    backlog = tmp_path / "backlog.json"
    backlog.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "kind": "ticket",
                        "key": f"ticket:{t}",
                        "ticket": t,
                        "repo": "omnimarket",
                        "title": t,
                    }
                    for t in tickets
                ]
            }
        ),
        encoding="utf-8",
    )
    feed = issues if issues is not None else [_issue(t) for t in tickets]
    request = ModelLabFillRequest(
        now=NOW,
        request={
            "lab_headroom": {
                "hosts": [{"name": "host-a", "admission": {"claude_slots": slots}}]
            }
        },
        lines=[f"MISSING lab-headroom:host-a | free Claude slots {slots}"],
        launch=None,
        state_dir=tmp_path / "state",
        backlog=str(backlog),
        runner=tmp_path / "runner.py",
        out_of_scope={},
        lanes_dir=tmp_path / "lanes",
        sources=ModelBacklogSources(
            tickets=feed_read or (lambda: ("u1", feed)),
            ledger_tickets=lambda: (set(), {}),
        ),
    )
    result = fill.HandlerLabFill(ledger_reader=rows).handle(request)
    return sent, result


def _note(result: fill.ModelLabFillResult) -> str:
    return next(row[2] for row in result.found if row[1] == "lab-fill")


@pytest.mark.parametrize(
    ("outcome", "at"),
    [
        ("done", "2026-10-25T20:00:00Z"),
        ("handed-off", "2026-10-26T01:00:00Z"),
        ("skipped-owned", "2026-10-26T01:00:00Z"),
        ("skipped", "2026-10-26T01:00:00Z"),
        ("blocked", "2026-10-26T14:00:00Z"),
        ("partial", "2026-10-26T14:00:00Z"),
    ],
)
def test_settled_or_retry_wait_ticket_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, at: str
) -> None:
    sent, result = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1", "OMN-4"],
        ledger=[_terminal("OMN-1", outcome, at)],
    )
    assert sent == ["OMN-4"]
    assert "held_back=1" in _note(result)


@pytest.mark.parametrize(
    ("outcome", "at"),
    [
        ("done", "2026-10-25T19:00:00Z"),
        ("blocked", "2026-10-26T13:00:00Z"),
        ("failed", "2026-10-26T19:00:00Z"),
    ],
)
def test_settled_hold_lapses_and_other_outcomes_do_not_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, at: str
) -> None:
    sent, _ = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1"],
        ledger=[_terminal("OMN-1", outcome, at)],
    )
    assert sent == ["OMN-1"]


def test_settled_hold_reads_the_newest_terminal_of_the_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, _ = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1"],
        ledger=[
            _terminal("OMN-1", "done", "2026-10-26T01:00:00Z"),
            _terminal("OMN-1", "failed", "2026-10-26T18:00:00Z"),
        ],
    )
    assert sent == ["OMN-1"]


def test_settled_rows_unread_send_no_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, result = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1"],
        ledger_error="reader down",
    )
    assert sent == []
    assert any(row[1] == "lab-fill-priority" for row in result.found)


def test_blocked_ticket_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, _ = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1", "OMN-4"],
        issues=[_issue("OMN-1", blocked_by=["OMN-9"]), _issue("OMN-4")],
    )
    assert sent == ["OMN-4"]


def test_held_label_ticket_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, _ = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1", "OMN-4"],
        issues=[_issue("OMN-1", labels=["On-Hold"]), _issue("OMN-4")],
    )
    assert sent == ["OMN-4"]


def test_tickets_are_sent_in_class_order_and_counted_per_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, result = _run(
        tmp_path, monkeypatch, tickets=["OMN-1", "OMN-2", "OMN-3", "OMN-4"]
    )
    assert sent == ["OMN-3", "OMN-2", "OMN-1", "OMN-4"]
    assert "classes=wave-0:1+process-speed:1+rest:2 " in _note(result)


def test_without_settings_the_order_and_note_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, result = _run(
        tmp_path,
        monkeypatch,
        tickets=["OMN-1", "OMN-3"],
        ledger=[_terminal("OMN-1", "done", "2026-10-26T19:00:00Z")],
        settings=None,
    )
    assert sent == ["OMN-1", "OMN-3"]
    assert "classes=" not in _note(result)


def test_invalid_settings_order_send_no_ticket_and_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent, result = _run(
        tmp_path, monkeypatch, tickets=["OMN-1"], settings={"rest_class": "rest"}
    )
    assert sent == []
    assert any(row[1] == "lab-fill-priority" for row in result.found)


def test_blocked_relations_unread_send_no_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> tuple[str, list[dict[str, Any]]]:
        raise RuntimeError("relations read refused")

    sent, result = _run(tmp_path, monkeypatch, tickets=["OMN-1"], feed_read=refuse)
    assert sent == []
    assert any(row[1] == "lab-fill-priority" for row in result.found)


def test_blocked_reads_are_asked_for_though_the_coordination_rule_skips_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = feed_source.InMemoryTicketSource(
        [
            _issue("OMN-1", blocked_by=["OMN-9"], labels=["launch"]),
            _issue("OMN-9", labels=["launch"]),
        ]
    )
    monkeypatch.setattr(feed_source, "resolve_ticket_service", lambda *_a: service)
    monkeypatch.setattr(
        feed_source,
        "ticket_source",
        lambda _env: SimpleNamespace(
            assignee="u1", labels=("launch",), status_types=("unstarted",), limit=50
        ),
    )
    monkeypatch.setattr(
        feed_source,
        "coordination",
        lambda _env: SimpleNamespace(dependencies=None),
    )
    _operator, issues = feed_source.read_open_launch_issues({}, with_blockers=True)
    assert {i["id"]: i["blocked_by"] for i in issues} == {
        "OMN-1": ["OMN-9"],
        "OMN-9": [],
    }


def test_settled_rows_are_read_through_the_sources_without_an_injected_reader() -> None:
    priority = ModelFillPriorityOverlay(**SETTINGS)
    asked: list[int] = []

    def terminals(hours: int) -> list[str]:
        asked.append(hours)
        return [_terminal("OMN-1", "done", "2026-10-26T01:00:00Z")]

    sources = ModelBacklogSources(
        tickets=lambda: ("u1", [_issue("OMN-1")]), ticket_terminals=terminals
    )
    held, unread = fill.read_ticket_holds(priority, sources, None, NOW)
    assert (list(held), unread, asked) == (["OMN-1"], "", [24])
