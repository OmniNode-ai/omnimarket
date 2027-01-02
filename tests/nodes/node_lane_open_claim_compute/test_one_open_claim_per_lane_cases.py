# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""More histories answered by hand (OMN-28694): the decision's table and the append step's caller lines."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_work_ledger_serve_mode_overlay import (
    ModelWorkLedgerServeModeOverlay,
)
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import (
    handler_work_ledger_append_effect as append_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreRecordError,
    LedgerStoreUnavailableError,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
    decide,
    replace_history_reads,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_fact,
    claim_row,
    closing_fact,
    new_lane,
    terminal_row,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_append import (
    database,
    serves,
)

__all__ = ["database", "serves"]

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

_EARLY, _LATE = "2026-12-01T09:00:00Z", "2026-12-01T12:00:00Z"

_TABLE: dict[str, tuple[list[dict[str, Any]], str, bool, str, tuple[str, ...]]] = {
    "an_older_open_claim_counts_beside_a_closed_newer_one": (
        [claim_fact(1, "r1"), claim_fact(2, "r2"), closing_fact(3, 2, "r2")],
        "r3",
        True,
        "refuse",
        ("r1",),
    ),
    "one_closing_row_frees_one_claim_of_a_shared_stamp": (
        [claim_fact(1, "r1"), claim_fact(2, "r2"), closing_fact(3, 2, "")],
        "r3",
        True,
        "refuse",
        ("r1",),
    ),
    "a_closing_row_of_another_run_frees_nothing": (
        [claim_fact(1, "r2"), closing_fact(2, 1, "r1")],
        "r3",
        True,
        "refuse",
        ("r2",),
    ),
    "a_closing_row_without_a_run_frees_its_claim": (
        [claim_fact(1, "r1"), closing_fact(2, 1, "")],
        "r2",
        True,
        "accept",
        (),
    ),
    "a_closing_row_that_closes_none_frees_nothing": (
        [claim_fact(1, "r1"), closing_fact(2, None, "r1")],
        "r2",
        True,
        "refuse",
        ("r1",),
    ),
    "stamps_decide_nothing": (
        [claim_fact(1, "r1", _LATE), closing_fact(2, 1, "r1", _EARLY)],
        "r2",
        True,
        "accept",
        (),
    ),
    "a_later_stamp_before_in_the_store_frees_nothing": (
        [closing_fact(1, 2, "r1", _LATE), claim_fact(2, "r1", _EARLY)],
        "r2",
        True,
        "refuse",
        ("r1",),
    ),
    "a_row_of_another_writer_holds_nothing": (
        [claim_fact(1, "r1", runner=False)],
        "r2",
        True,
        "accept",
        (),
    ),
    "an_unread_history_refuses_with_rows_present": (
        [claim_fact(1, "r1"), closing_fact(2, 1, "r1")],
        "r2",
        False,
        "refuse",
        (),
    ),
}


@pytest.mark.parametrize("name", list(_TABLE))
def test_one_open_claim_per_lane_cases_decision(name: str) -> None:
    rows, asked, read, verdict, outstanding = _TABLE[name]
    assert decide(rows, asked, read) == (verdict, outstanding)


def test_one_open_claim_per_lane_cases_recorded_pairs_in_order(serves: Any) -> None:
    ledger = serves()
    first, second = new_lane(), new_lane()
    for lane, held, turned, t1, t2, host in (
        (first, "rlane-q-700bdc", "rlane-q-c8e50c", "17:12:04", "17:12:10", "h1"),
        (second, "rlane-q-ce217a", "rlane-q-9f0000", "16:24:58", "17:12:08", "h2"),
    ):
        opened = ledger.send(claim_row(lane, held, f"2026-12-01T{t1}Z"))
        assert opened.status == "accepted", opened.message
        refused = ledger.send(
            claim_row(lane, turned, f"2026-12-01T{t2}Z", host=host), host=1
        )
        assert refused.status == "refused", refused.message
        assert f"run={held} host=h1 at=2026-12-01T{t1}Z" in refused.message
        assert f"lane-open: lane={lane}" in refused.message


def test_one_open_claim_per_lane_cases_order_is_the_stores_not_the_stamps(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T12:00:00Z"))
    closed = ledger.send(
        terminal_row(lane, "rlane-a-1", "2026-12-01T09:00:00Z", "2026-12-01T12:00:00Z")
    )
    assert closed.status == "accepted", closed.message
    after = ledger.send(claim_row(lane, "rlane-a-2", "2026-12-01T08:00:00Z"))
    assert after.status == "accepted", after.message


def test_one_open_claim_per_lane_cases_child_claims_are_resolved_before_dropped(
    serves: Any,
) -> None:
    ledger, lane = serves("off"), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    ledger.send(
        claim_row(
            lane,
            "rlane-a-2",
            "2026-12-01T10:01:00Z",
            ticket="OMN-2",
            parent_ticket="OMN-1",
        )
    )
    # A closing row with no named stamp and another ticket closes the newest CLAIM: the child's.
    closing = terminal_row(lane, None, "2026-12-01T10:02:00Z").replace(
        "ticket=OMN-1", "ticket=OMN-3"
    )
    assert ledger.send(closing).status == "accepted"
    for serve in ledger.serves:
        apply_setting(serve, "refuse")
    answer = ledger.send(claim_row(lane, "rlane-a-3", "2026-12-01T10:03:00Z"))
    assert answer.status == "refused", answer.message
    assert "run=rlane-a-1" in answer.message


def test_one_open_claim_per_lane_cases_a_stale_replacement_close_leaves_the_successor_open(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    stamp = "2026-12-01T10:00:00Z"
    ledger.send(claim_row(lane, "rlane-a-old", stamp))
    assert (
        ledger.send(
            terminal_row(lane, "rlane-a-old", "2026-12-01T10:05:00Z", stamp)
        ).status
        == "accepted"
    )
    assert ledger.send(claim_row(lane, "rlane-a-new", stamp)).status == "accepted"
    # The old run's replacement close names the shared stamp; the resolver gives the newest CLAIM.
    assert (
        ledger.send(
            terminal_row(lane, "rlane-a-old", "2026-12-01T10:06:00Z", stamp)
        ).status
        == "accepted"
    )
    third = ledger.send(claim_row(lane, "rlane-a-3", "2026-12-01T10:07:00Z"))
    assert third.status == "refused", third.message
    assert "run=rlane-a-new" in third.message


def test_one_open_claim_per_lane_cases_a_batch_may_close_then_claim(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    both = ledger.send(
        terminal_row(lane, "rlane-a-1", "2026-12-01T10:05:00Z", "2026-12-01T10:00:00Z"),
        claim_row(lane, "rlane-a-2", "2026-12-01T10:06:00Z"),
    )
    assert both.status == "accepted", both.message


@pytest.mark.parametrize("host", ["cloud", "cloud:account-a"])
def test_one_open_claim_per_lane_cases_cloud_places_are_not_judged(
    serves: Any, host: str
) -> None:
    ledger, lane = serves(), new_lane()
    ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    answer = ledger.send(
        claim_row(lane, "rlane-a-2", "2026-12-01T10:01:00Z", host=host)
    )
    assert answer.status == "accepted", answer.message


@pytest.mark.parametrize("error", [LedgerStoreRecordError, LedgerStoreUnavailableError])
def test_one_open_claim_per_lane_cases_a_history_that_cannot_be_read_admits_nothing(
    serves: Any, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    ledger, lane = serves(), new_lane()
    store = ledger.stores[0]

    def broken(lane: str, original: Any) -> Any:
        raise error("no history")

    replace_history_reads(monkeypatch, store, broken)
    answer = ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    if error is LedgerStoreRecordError:
        assert answer.status == "refused", (answer.status, answer.message)
        assert "lane-open-unread" in answer.message
    else:
        assert answer.status == "retry", (answer.status, answer.message)
    monkeypatch.undo()
    assert lane not in ledger.text()


def test_one_open_claim_per_lane_cases_off_reads_no_history(
    serves: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, lane = serves("off"), new_lane()

    def unwanted(asked: str, original: Any) -> Any:
        raise AssertionError("the history was read with the setting off")

    replace_history_reads(monkeypatch, ledger.stores[0], unwanted)
    answer = ledger.send(claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    assert answer.status == "accepted", answer.message


def _send(handler: Any, row: str) -> Any:
    request_id = uuid4()
    request = ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=row.replace("{req}", str(request_id)),
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at="2026-12-01T10:00:00Z",
    )
    return handler.handle(request, writer_principal="developer")


class _FileJudge:
    """A file ledger in memory: the runner appends, the reader reads."""

    def __init__(self) -> None:
        self.text = ""

    def append(self, rows: str) -> Any:
        self.text += rows if rows.endswith("\n") else rows + "\n"
        return type("Result", (), {"exit_code": 0, "stdout": "", "stderr": ""})()

    def read_text(self) -> str:
        return self.text


@pytest.mark.parametrize("setting", [None, "refuse"])
def test_one_open_claim_per_lane_cases_the_file_path_cannot_judge(
    setting: str | None,
) -> None:
    ledger = _FileJudge()
    handler = HandlerWorkLedgerAppendEffect(
        ledger,
        ledger,
        "h1",
        writer_principals=("developer",),
    )
    apply_setting(handler, setting)
    request_id = uuid4()
    row = claim_row(new_lane(), "rlane-a-1", "2026-12-01T10:00:00Z")
    request = ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=row.replace("{req}", str(request_id)),
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at="2026-12-01T10:00:00Z",
    )
    answer = handler.handle(request, writer_principal="developer")
    assert answer.status == "accepted", answer.message
    assert "rlane-a-1" in ledger.text
    if setting == "refuse":
        assert "not-judged-here" in answer.message


@pytest.mark.parametrize(
    ("value", "status"),
    [(None, "accepted"), ("off", "accepted"), ("refuse", "refused")],
)
def test_one_open_claim_per_lane_cases_an_unbound_serve_reads_the_stored_value(
    monkeypatch: pytest.MonkeyPatch, value: str | None, status: str
) -> None:
    record = ModelWorkLedgerServeModeOverlay.model_validate(
        {} if value is None else {"lane_open_claims": value}
    )
    monkeypatch.setattr(append_handler, "load_serve_mode", lambda *_: record)
    handler = database_serve_handler("h1", ("developer",), "operator")
    handler.bind_bus(InMemoryBusLedgerStore(), InMemoryBusLedgerJudge(), None)
    lane = new_lane()
    first = _send(handler, claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    assert first.status == "accepted", first.message
    second = _send(handler, claim_row(lane, "rlane-a-2", "2026-12-01T10:01:00Z"))
    assert second.status == status, second.message


def test_one_open_claim_per_lane_cases_an_unreadable_setting_turns_nothing_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any) -> Any:
        raise NodeOverlayError("work_ledger_serve_mode: unreadable")

    monkeypatch.setattr(append_handler, "load_serve_mode", broken)
    handler = database_serve_handler("h1", ("developer",), "operator")
    store = InMemoryBusLedgerStore()
    handler.bind_bus(store, InMemoryBusLedgerJudge(), None)
    lane = new_lane()
    answer = _send(handler, claim_row(lane, "rlane-a-1", "2026-12-01T10:00:00Z"))
    assert answer.status == "accepted", (answer.status, answer.message)
    assert "setting-unread" in answer.message
    assert lane in store.text()


def test_one_open_claim_per_lane_cases_setting_takes_only_off_and_refuse() -> None:
    with pytest.raises(ValueError, match="lane_open_claims"):
        ModelWorkLedgerServeModeOverlay.model_validate({"lane_open_claims": "mark"})
