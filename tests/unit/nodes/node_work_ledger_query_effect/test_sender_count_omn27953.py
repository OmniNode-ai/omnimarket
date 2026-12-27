# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger-query member counts the requests it takes per sender (OMN-27953, AC3).

One summary line in the member's own log carries every sender's count for one window, so who
asked how often is read once, not rebuilt from the per-request counting lines.
"""

from __future__ import annotations

import importlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.work_ledger_query import EnumWorkLedgerQueryKind
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query_expiry import (
    HandlerWorkLedgerQueryExpiry,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_sender_counts import (
    load_sender_count_settings,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    claim_entity,
    request,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
PREFIX = "ledger-query sender-counts "


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def _fresh_member_counts() -> None:
    from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
        work_ledger_sender_counts,
    )

    work_ledger_sender_counts.member_sender_counts.cache_clear()


def _member(clock: Clock) -> HandlerWorkLedgerQueryExpiry:
    return HandlerWorkLedgerQueryExpiry(
        now=clock, reader=FakeStateReader((claim_entity(),))
    )


def _ask(member: HandlerWorkLedgerQueryExpiry, **fields: object) -> object:
    return member.handle(request(EnumWorkLedgerQueryKind.OPEN_CLAIMS, **fields))


def _summaries(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    lines = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith(PREFIX)
    ]
    return [
        {
            "total": int(line.split(" total=")[1].split()[0]),
            "counts": json.loads(line.split(" counts=", 1)[1]),
        }
        for line in lines
    ]


def test_sender_count_of_one_window_is_read_from_one_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    # The runtime builds one handler per route; both count into the one member.
    point, window_route = _member(clock), _member(clock)
    with caplog.at_level(logging.INFO):
        _ask(point, sender="reader:pause-check@a")
        _ask(point, sender="reader:pause-check@a")
        _ask(window_route, sender="reader:ledger-catchup")
        _ask(window_route)
        assert _summaries(caplog) == []
        clock.now = NOW + timedelta(seconds=window)
        _ask(point, sender="reader:drain-map")
    assert _summaries(caplog) == [
        {
            "total": 4,
            "counts": {
                "reader:pause-check@a": 2,
                "reader:ledger-catchup": 1,
                "none": 1,
            },
        }
    ]


def test_sender_count_starts_again_in_the_next_window(
    caplog: pytest.LogCaptureFixture,
) -> None:
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    with caplog.at_level(logging.INFO):
        _ask(member, sender="first")
        clock.now = NOW + timedelta(seconds=window)
        _ask(member, sender="second")
        clock.now = NOW + timedelta(seconds=2 * window)
        _ask(member, sender="third")
    assert [s["counts"] for s in _summaries(caplog)] == [{"first": 1}, {"second": 1}]


def test_sender_count_of_a_later_window_holds_every_request_of_that_window(
    caplog: pytest.LogCaptureFixture,
) -> None:
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    with caplog.at_level(logging.INFO):
        _ask(member, sender="first")
        clock.now = NOW + timedelta(seconds=window)
        _ask(member, sender="second")
        # Still inside the window the line above opened: counted there, not logged.
        clock.now = NOW + timedelta(seconds=window + 1)
        _ask(member, sender="second")
        clock.now = NOW + timedelta(seconds=2 * window)
        _ask(member, sender="third")
    assert [s["counts"] for s in _summaries(caplog)] == [{"first": 1}, {"second": 2}]


def test_sender_count_counts_a_request_that_expired_unanswered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    with caplog.at_level(logging.INFO):
        assert (
            _ask(
                member,
                sender="gone",
                requested_at=NOW - timedelta(seconds=60),
                max_age_seconds=1,
            )
            is None
        )
        clock.now = NOW + timedelta(seconds=window)
        _ask(member, sender="live")
    assert [s["counts"] for s in _summaries(caplog)] == [{"gone": 1}]


def test_sender_count_past_the_declared_bound_is_counted_as_other(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = load_sender_count_settings(CONTRACT)
    clock = Clock()
    member = _member(clock)
    with caplog.at_level(logging.INFO):
        for index in range(settings.max_senders + 3):
            _ask(member, sender=f"lane-{index}")
        clock.now = NOW + timedelta(seconds=settings.window_seconds)
        _ask(member, sender="next")
    (summary,) = _summaries(caplog)
    counts = summary["counts"]
    assert isinstance(counts, dict)
    assert counts["other"] == 3
    assert len(counts) == settings.max_senders + 1
    assert summary["total"] == settings.max_senders + 3


def test_sender_count_holds_the_requests_of_every_route_the_contract_declares(
    caplog: pytest.LogCaptureFixture,
) -> None:
    window = load_sender_count_settings(CONTRACT).window_seconds
    routes = yaml.safe_load(CONTRACT.read_text())["handler_routing"]["handlers"]
    clock = Clock()
    members = [
        getattr(
            importlib.import_module(route["handler"]["module"]),
            route["handler"]["name"],
        )(now=clock, reader=FakeStateReader((claim_entity(),)))
        for route in routes
    ]
    with caplog.at_level(logging.INFO):
        for route, member in zip(routes, members, strict=True):
            _ask(member, sender=route["operation"])
        clock.now = NOW + timedelta(seconds=window)
        # Stamped a window ago and taken now: the window passes by the member's clock.
        _ask(
            members[0],
            sender="queued",
            requested_at=NOW,
            max_age_seconds=int(2 * window),
        )
    assert [s["counts"] for s in _summaries(caplog)] == [
        {route["operation"]: 1 for route in routes}
    ]
