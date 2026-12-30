# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue backfill compute derives queue lines from live sources (OMN-27478).

Exemplar: node_floor_fill_lines_compute and its tests. Recorded inputs: the ruling
mechanism audit JSON as queue-status prints it, the 2026-12-13 snapshot failure (the
ticket feed unreadable) and a live CLAIM on one ticket.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    row_verdict,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures" / "queue_backfill"
#: The site a ticket declares; a code line with none is refused by the queue door (OMN-27720).
SITE = "omnimarket@dev:src/omnimarket/__init__.py"


def ticket(tid: str, state: str = "Backlog", **kw: Any) -> dict[str, Any]:
    return {
        "id": tid,
        "title": f"title {tid}",
        "state": state,
        "criteria": ["AC1: x"],
        "fix_site": SITE,
        **kw,
    }


def rulings_from_recorded_json() -> list[dict[str, Any]]:
    data = json.loads((FIXTURES / "ruling_mechanisms.json").read_text())
    return [
        {
            "ts": u["ts"],
            "pending_ticket": ticket(u["pending_ticket"]),
            "mechanisms": u["mechanisms"],
        }
        for u in data["unmechanized"]
    ]


def run(**kw: Any) -> Any:
    return HandlerQueueBackfill().handle(ModelQueueBackfillRequest(**kw))


def test_ruling_json_fixture_yields_one_line_per_unmechanized_ruling() -> None:
    result = run(rulings=rulings_from_recorded_json())
    tickets = [line.ticket for line in result.lines]
    assert tickets == ["OMN-27155", "OMN-27470", "OMN-27477", "OMN-27478"]
    assert all(line.source == "ruling" for line in result.lines)
    assert result.queue_empty_line is None


def test_ruling_with_merged_pr_queues_the_link_or_wiring_fix() -> None:
    rulings = rulings_from_recorded_json()
    rulings[0]["merged_pr"] = "OmniNode-ai/omnimarket#1234"
    result = run(rulings=rulings)
    first = result.lines[0]
    assert "omnimarket#1234" in first.text
    assert "link" in first.text
    assert "wiring" in first.text


def test_live_claim_holds_ticket_back() -> None:
    result = run(rulings=rulings_from_recorded_json(), live_claim_tickets=["OMN-27478"])
    assert "OMN-27478" not in [line.ticket for line in result.lines]
    assert ("OMN-27478", "live-claim") in [(s.ticket, s.reason) for s in result.skipped]


def test_snapshot_failure_prints_ticket_feed_unread_not_queue_empty() -> None:
    result = run(
        unread_sources=[
            {"source": "ticket-feed", "reason": "snapshot failed 2026-12-13"}
        ]
    )
    assert result.queue_empty_line is None
    assert len(result.unread_lines) == 1
    assert result.unread_lines[0].startswith("TICKET-FEED-UNREAD")
    assert "snapshot failed" in result.unread_lines[0]


def test_other_unread_source_prints_source_unread() -> None:
    result = run(unread_sources=[{"source": "ruling-audit", "reason": "reader down"}])
    assert result.unread_lines == [
        "SOURCE-UNREAD source=ruling-audit reason=reader down"
    ]
    assert result.queue_empty_line is None


def test_unread_source_still_emits_lines_from_readable_ones() -> None:
    result = run(
        unread_sources=[{"source": "ticket-feed", "reason": "down"}],
        rulings=rulings_from_recorded_json(),
    )
    assert len(result.lines) == 4
    assert len(result.unread_lines) == 1


def test_queue_empty_only_when_every_source_read_and_nothing_to_queue() -> None:
    result = run()
    assert result.lines == []
    assert result.queue_empty_line == "QUEUE-EMPTY"


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"state": "Done"}, "done"),
        ({"state": "Canceled"}, "canceled"),
        ({"collaborator": True}, "collaborator"),
        ({"umbrella": True}, "umbrella"),
    ],
)
def test_sprint_ticket_skip_rules(kw: dict[str, Any], reason: str) -> None:
    result = run(sprint_tickets=[ticket("OMN-1", **kw), ticket("OMN-2")])
    assert [line.ticket for line in result.lines] == ["OMN-2"]
    assert [(s.ticket, s.reason) for s in result.skipped] == [("OMN-1", reason)]


def test_readiness_goal_items_first_cloud_dev_before_delegation_before_process() -> (
    None
):
    reds = [
        {
            "criterion": "key-in-pod",
            "environment": "dev",
            "goal_rank": 2,
            "ticket": ticket("OMN-30"),
        },
        {
            "criterion": "cloud-delegation",
            "environment": "dev",
            "goal_rank": 1,
            "ticket": ticket("OMN-20"),
        },
        {
            "criterion": "teammates-connected",
            "environment": "dev",
            "goal_rank": 0,
            "ticket": ticket("OMN-10"),
        },
    ]
    result = run(readiness_reds=reds, sprint_tickets=[ticket("OMN-40")])
    assert [line.ticket for line in result.lines] == [
        "OMN-10",
        "OMN-20",
        "OMN-30",
        "OMN-40",
    ]
    assert result.lines[0].source == "readiness"
    assert "teammates-connected" in result.lines[0].text
    assert "dev" in result.lines[0].text


def test_readiness_red_whose_ticket_is_skipped_is_not_queued() -> None:
    reds = [
        {
            "criterion": "c",
            "environment": "dev",
            "goal_rank": 0,
            "ticket": ticket("OMN-10", collaborator=True),
        },
    ]
    result = run(readiness_reds=reds)
    assert result.lines == []
    assert result.skipped[0].reason == "collaborator"


def test_readiness_red_without_ticket_quotes_no_criterion_and_is_skipped() -> None:
    result = run(
        readiness_reds=[{"criterion": "c", "environment": "dev", "goal_rank": 0}]
    )
    assert result.lines == []
    assert [(s.ticket, s.reason, s.row_id) for s in result.skipped] == [
        ("NONE", "no-criteria", "q-readiness-c-dev")
    ]


def test_ticket_is_queued_once_across_sources() -> None:
    result = run(
        readiness_reds=[
            {
                "criterion": "c",
                "environment": "dev",
                "goal_rank": 0,
                "ticket": ticket("OMN-10"),
            }
        ],
        sprint_tickets=[ticket("OMN-10")],
    )
    assert [line.ticket for line in result.lines] == ["OMN-10"]
    assert ("OMN-10", "duplicate") in [(s.ticket, s.reason) for s in result.skipped]


def test_already_queued_ticket_is_skipped() -> None:
    result = run(sprint_tickets=[ticket("OMN-10")], queued_tickets=["OMN-10"])
    assert result.lines == []
    assert result.skipped[0].reason == "already-queued"


def test_exception_class_seen_twice_without_lane_is_skipped_by_name() -> None:
    result = run(
        exception_classes=[
            {"name": "settings-store-outage", "seen": 2, "has_mechanize_lane": False},
            {"name": "once", "seen": 1, "has_mechanize_lane": False},
            {"name": "covered", "seen": 5, "has_mechanize_lane": True},
        ]
    )
    assert result.lines == []
    assert [(s.row_id, s.reason) for s in result.skipped] == [
        ("q-exception-settings-store-outage", "no-criteria")
    ]


def test_ruling_without_pending_ticket_is_skipped() -> None:
    result = run(rulings=[{"ts": "2026-12-12T16:58:31Z", "mechanisms": []}])
    assert result.lines == []
    assert result.skipped[0].reason == "no-pending-ticket"


def test_at_least_ten_valid_lines_from_a_full_input() -> None:
    result = run(
        readiness_reds=[
            {
                "criterion": f"c{i}",
                "environment": "dev",
                "goal_rank": i % 3,
                "ticket": ticket(f"OMN-{100 + i}"),
            }
            for i in range(4)
        ],
        sprint_tickets=[ticket(f"OMN-{200 + i}") for i in range(4)],
        rulings=rulings_from_recorded_json(),
        exception_classes=[{"name": "x", "seen": 3, "has_mechanize_lane": False}],
    )
    assert len(result.lines) >= 10
    for line in result.lines:
        cells = line.tsv.split("\t")
        assert len(cells) == 7
        assert cells[0] == line.lane
        assert cells[1] == line.ticket
        assert "\n" not in line.tsv


def tracker_row(
    row_id: str, label: str, tid: str, state: str = "Backlog", **kw: Any
) -> dict[str, Any]:
    return {
        "row_id": row_id,
        "label": label,
        "ticket": ticket(
            tid,
            state,
            repo="omnimarket",
            fix_site="omnimarket@dev:src/omnimarket/x.py",
            criteria=["AC1: x"],
        ),
        "next_step": f"next step of {row_id}",
        **kw,
    }


def test_tracker_rows_stalled_or_dropped_become_lines() -> None:
    result = run(
        tracker_rows=[
            tracker_row("R1", "STALLED", "OMN-1001"),
            tracker_row("R2", "DROPPED", "OMN-1002", state="Todo"),
            tracker_row("R3", "STALLED", "OMN-1001"),
        ]
    )
    assert [line.lane for line in result.lines] == [
        "q-tracker-omn-1001",
        "q-tracker-omn-1002",
    ]
    assert all(line.source == "tracker" for line in result.lines)
    assert "R1" in result.lines[0].text
    assert "next step of R1" in result.lines[0].text
    assert "R2" in result.lines[1].text
    assert result.queue_empty_line is None
    assert [(s.ticket, s.reason) for s in result.skipped] == [("OMN-1001", "duplicate")]


def test_tracker_rows_open_pr_mac_only_and_live_claim_are_named_skipped() -> None:
    result = run(
        tracker_rows=[
            tracker_row("R1", "STALLED", "OMN-2001", has_open_pr=True),
            tracker_row("R2", "DROPPED", "OMN-2002", mac_only=True),
            tracker_row("R3", "STALLED", "OMN-2003"),
            tracker_row("R4", "ACTIVE", "OMN-2004"),
        ],
        live_claim_tickets=["OMN-2003"],
    )
    assert result.lines == []
    assert {(s.ticket, s.reason) for s in result.skipped} == {
        ("OMN-2001", "has-open-pr"),
        ("OMN-2002", "mac-only"),
        ("OMN-2003", "live-claim"),
    }


def test_queue_empty_not_printed_while_a_tracker_row_is_admitted() -> None:
    admitted = run(tracker_rows=[tracker_row("R1", "STALLED", "OMN-3001")])
    assert admitted.queue_empty_line is None
    assert len(admitted.lines) == 1
    none_admitted = run(
        tracker_rows=[tracker_row("R1", "STALLED", "OMN-3001", has_open_pr=True)]
    )
    assert none_admitted.queue_empty_line == "QUEUE-EMPTY"


def _row_on(row: dict[str, Any], **ticket_kw: Any) -> dict[str, Any]:
    return {**row, "ticket": {**row["ticket"], **ticket_kw}}


def test_prs_terminal_reading_line() -> None:
    row = tracker_row("R1", "STALLED", "OMN-4001", prs_terminal=True)
    result = run(tracker_rows=[row], read_at="2026-12-18T06:00:00Z")
    assert len(result.lines) == 1
    line = result.lines[0]
    assert line.source == "tracker"
    assert line.ticket == "OMN-4001"
    assert "kind: analysis" in line.brief
    assert any(b.startswith("proves:") for b in line.brief)
    assert "Read at: 2026-12-18T06:00:00Z" in line.brief
    assert not any(b.startswith("fix-site:") for b in line.brief)
    text = " ".join(line.brief)
    assert "next step of R1" in text
    assert "TERMINAL" in text
    # a row without prs_terminal keeps the code-change route
    code = run(tracker_rows=[tracker_row("R2", "STALLED", "OMN-4002")]).lines[0]
    assert any(b.startswith("fix-site:") for b in code.brief)
    assert "kind: analysis" not in code.brief


def test_prs_terminal_row_without_fix_site_is_still_admitted() -> None:
    row = _row_on(
        tracker_row("R1", "DROPPED", "OMN-4003", prs_terminal=True), fix_site=""
    )
    result = run(tracker_rows=[row])
    assert [line.ticket for line in result.lines] == ["OMN-4003"]


def test_prs_terminal_row_with_live_claim_prints_its_row_id() -> None:
    row = tracker_row("R1", "STALLED", "OMN-4004", prs_terminal=True)
    result = run(tracker_rows=[row], live_claim_tickets=["OMN-4004"])
    assert result.lines == []
    assert [(s.row_id, s.ticket, s.reason) for s in result.skipped] == [
        ("R1", "OMN-4004", "live-claim")
    ]


def test_umbrella_row_needs_child_ticket() -> None:
    umbrella = _row_on(
        tracker_row("R1", "STALLED", "OMN-4010", area="queue"), umbrella=True
    )
    child = tracker_row("R2", "STALLED", "OMN-4011", area="queue")
    result = run(tracker_rows=[umbrella, umbrella, child])
    assert [line.ticket for line in result.lines] == ["OMN-4011"]
    assert result.printed_lines == ["NEEDS-CHILD-TICKET R1 queue"]


def test_done_ticket_row_close_line() -> None:
    rows = [
        tracker_row("R1", "STALLED", "OMN-4020", "Done"),
        tracker_row("R2", "DROPPED", "OMN-4021", "Canceled"),
        tracker_row("R3", "STALLED", "OMN-4022", "Duplicate"),
    ]
    result = run(tracker_rows=rows)
    assert result.lines == []
    assert result.printed_lines == [
        "CLOSE-ROW R1 OMN-4020 Done",
        "CLOSE-ROW R2 OMN-4021 Canceled",
        "CLOSE-ROW R3 OMN-4022 Duplicate",
    ]


def test_every_tracker_skip_prints_its_row_id() -> None:
    result = run(
        tracker_rows=[
            tracker_row("R1", "STALLED", "OMN-4030", has_open_pr=True),
            tracker_row("R2", "STALLED", "OMN-4031", mac_only=True),
        ]
    )
    assert [(s.row_id, s.reason) for s in result.skipped] == [
        ("R1", "has-open-pr"),
        ("R2", "mac-only"),
    ]


def _bare(row_id: str, tid: str, **kw: Any) -> dict[str, Any]:
    """A tracker row whose ticket fact is bare: the id only, no criteria."""
    return {
        "row_id": row_id,
        "label": "STALLED",
        "ticket": {"id": tid},
        "next_step": f"next step of {row_id}",
        **kw,
    }


def test_bare_fact_for_a_claimed_ticket_prints_live_claim_with_its_row_id() -> None:
    result = run(
        tracker_rows=[_bare("R1", "OMN-4040")], live_claim_tickets=["OMN-4040"]
    )
    assert result.lines == []
    assert [(s.row_id, s.ticket, s.reason) for s in result.skipped] == [
        ("R1", "OMN-4040", "live-claim")
    ]


def test_bare_fact_for_a_queued_ticket_prints_already_queued_with_its_row_id() -> None:
    result = run(tracker_rows=[_bare("R1", "OMN-4041")], queued_tickets=["OMN-4041"])
    assert result.lines == []
    assert [(s.row_id, s.ticket, s.reason) for s in result.skipped] == [
        ("R1", "OMN-4041", "already-queued")
    ]


def test_bare_fact_unclaimed_is_needs_proves_with_its_row_id() -> None:
    result = run(tracker_rows=[_bare("R1", "OMN-4042")])
    assert [(s.row_id, s.ticket, s.reason) for s in result.skipped] == [
        ("R1", "OMN-4042", "needs-proves")
    ]


def test_reading_answered_done_closes_the_row() -> None:
    row = tracker_row(
        "R1", "STALLED", "OMN-4050", prs_terminal=True, reading_answer="done"
    )
    result = run(tracker_rows=[row])
    assert result.lines == []
    assert result.skipped == []
    assert result.printed_lines == ["CLOSE-ROW R1 OMN-4050 read-answered"]


def test_reading_answered_blocked_is_not_resent() -> None:
    row = tracker_row(
        "R1", "STALLED", "OMN-4051", prs_terminal=True, reading_answer="blocked"
    )
    result = run(tracker_rows=[row])
    assert result.lines == []
    assert [(s.row_id, s.ticket, s.reason) for s in result.skipped] == [
        ("R1", "OMN-4051", "read-blocked")
    ]


def test_reading_answered_blocked_with_a_merge_since_is_admitted_again() -> None:
    row = tracker_row(
        "R1",
        "STALLED",
        "OMN-4052",
        prs_terminal=True,
        reading_answer="blocked",
        merged_since_answer=True,
    )
    result = run(tracker_rows=[row])
    assert [line.ticket for line in result.lines] == ["OMN-4052"]
    assert result.skipped == []


def test_reading_answered_partial_and_absent_behave_as_before() -> None:
    partial = tracker_row(
        "R1", "STALLED", "OMN-4053", prs_terminal=True, reading_answer="partial"
    )
    plain = tracker_row("R2", "STALLED", "OMN-4054", prs_terminal=True)
    result = run(tracker_rows=[partial, plain])
    assert [line.ticket for line in result.lines] == ["OMN-4053", "OMN-4054"]
    assert result.printed_lines == []


def test_reading_answer_is_ignored_while_a_pull_request_is_not_terminal() -> None:
    row = tracker_row("R1", "STALLED", "OMN-4055", reading_answer="done")
    result = run(tracker_rows=[row])
    assert [line.ticket for line in result.lines] == ["OMN-4055"]


def test_a_sprint_ticket_with_a_site_and_a_criterion_gives_a_line_the_queue_takes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-28003 AC5: a sprint line with no fix-site and no criteria quote is refused by the queue's intake."""
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    declared = ticket(
        "OMN-9001",
        fix_site="omnimarket@dev:src/omnimarket/__init__.py",
        repo="omnimarket",
        criteria=["AC1: it works -- falsifier: f"],
    )
    result = HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest.model_validate(
            {"sprint_tickets": [declared], "read_at": "2026-12-22T02:00:00Z"}
        )
    )
    (line,) = result.lines
    assert line.repo == "omnimarket"
    accepted, refused = split_lines(line.tsv, require_read_at=True)
    assert list(accepted) == [line.lane]
    assert refused == ()


def _source_request(source: str, fact: dict[str, Any]) -> dict[str, Any]:
    if source == "readiness":
        red = {"criterion": "c", "environment": "dev", "goal_rank": 0, "ticket": fact}
        return {"readiness_reds": [red]}
    if source == "ruling":
        return {"rulings": [{"ts": "2026-12-12T16:58:31Z", "pending_ticket": fact}]}
    return {"sprint_tickets": [fact]}


@pytest.mark.parametrize("source", ["readiness", "sprint", "ruling"])
def test_fill_line_site_parked_a_ticket_with_no_site_writes_no_line(
    source: str,
) -> None:
    """OMN-27720 AC3: the door refuses such a line as SITE-UNDECLARED, so it is skipped by name."""
    result = run(**_source_request(source, ticket("OMN-9101", fix_site="")))
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-9101", "NEEDS-SITE")
    ]


@pytest.mark.parametrize("source", ["readiness", "sprint", "ruling"])
def test_fill_line_site_door_every_source_declares_site_criteria_and_proves(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-27720 AC1: a sited ticket's line carries what the door reads, from every source."""
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    fact = ticket("OMN-9102", fix_site=SITE, repo="omnimarket")
    (line,) = run(**_source_request(source, fact)).lines
    assert line.repo == "omnimarket"
    brief = line.tsv.split("\t")[5].split("\\n")
    assert f"fix-site: {SITE}" in brief
    assert "ticket-criteria: OMN-9102" in brief
    assert "proves: AC1" in brief
    assert (
        row_verdict(
            "OMN-9102",
            "omnimarket",
            "-",
            "\n".join(brief),
            live_criteria=fact["criteria"],
            base_tree=lambda _repo, _base: {"src/omnimarket/__init__.py"},
            public_repos=(),
            parked={},
            now="2026-12-26T18:00:00Z",
        )
        == ()
    )


def test_fill_line_site_door_a_sited_ticket_with_no_provable_label_writes_no_line() -> (
    None
):
    fact = ticket("OMN-9103", fix_site=SITE, unprovable=["AC1"])
    result = run(sprint_tickets=[fact])
    assert result.lines == []
    assert [s.reason for s in result.skipped] == ["needs-proves"]
