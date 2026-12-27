# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger-query member counts the requests it takes per sender (OMN-27953, AC3).

One summary line in the member's own log carries every sender's count for one window, so who
asked how often is read once, not rebuilt from the per-request counting lines.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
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


def _member(
    clock: Clock, contract_path: Path | None = None
) -> HandlerWorkLedgerQueryExpiry:
    return HandlerWorkLedgerQueryExpiry(
        contract_path=contract_path,
        now=clock,
        reader=FakeStateReader((claim_entity(),)),
    )


def _contract(tmp_path: Path, section: object) -> Path:
    """The node's contract with ``section`` as its ``sender_counts`` (None drops it)."""
    document = yaml.safe_load(CONTRACT.read_text())
    if section is None:
        del document["work_ledger_query"]["sender_counts"]
    else:
        document["work_ledger_query"]["sender_counts"] = section
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(document))
    return path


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


_KIND = EnumWorkLedgerQueryKind
_EARLIER = NOW - timedelta(seconds=60)
_HISTORY = {"ledger_id": "a", "first_seq": 1, "last_seq": 2, "sources": ("b",)}
# Each kind of question with the fields it needs, then each field a request may carry, one at a time.
_REQUESTS: tuple[tuple[EnumWorkLedgerQueryKind, dict[str, object]], ...] = (
    *((kind, {}) for kind in (_KIND.ROWS, _KIND.OPEN_CLAIMS, _KIND.HOLDS)),
    *((kind, {}) for kind in (_KIND.NEWEST_PER_LANE, _KIND.RULINGS)),
    (_KIND.INBOX, {"lane": "a-lane"}),
    (_KIND.OPEN_RULINGS, {"ticket": "OMN-1"}),
    (_KIND.WINDOW_DIGEST, {"since": _EARLIER}),
    (_KIND.REPO_ROWS, {"since": _EARLIER, "repo": "omnimarket"}),
    (_KIND.LATE_ROWS, {"since": _EARLIER, "stored_delay_over_seconds": 1}),
    (_KIND.LATEST_STATE, {"subject_kind": "ticket"}),
    (_KIND.LATEST_STATE, {"tickets": ("OMN-1",)}),
    (_KIND.ROWS, {"since": _EARLIER}),
    (_KIND.ROWS, {"until": NOW}),
    (_KIND.ROWS, {"now": NOW}),
    (_KIND.ROWS, {"kinds": ("CLAIM",)}),
    (_KIND.ROWS, {"row_ref": "2026-12-26T20:00:00Z"}),
    (_KIND.ROWS, {"term": "word"}),
    (_KIND.ROWS, {"limit": 5}),
    (_KIND.ROWS, {"full": True}),
    (_KIND.ROWS, {"principal": "a-principal"}),
    (_KIND.ROWS, {"page_size": 5}),
    (_KIND.ROWS, {"page_size": 5, "cursor": "next"}),
    (_KIND.ROWS, {"page_size": 5, "lines_only": True}),
    (_KIND.ROWS, {"history": _HISTORY, "until": NOW, "run": "a-run"}),
    (_KIND.OPEN_CLAIMS, {"lane": "a-lane"}),
    (_KIND.OPEN_CLAIMS, {"lanes": ("a-lane", "b-lane")}),
    (_KIND.OPEN_CLAIMS, {"ticket": "OMN-1"}),
    (_KIND.OPEN_CLAIMS, {"pr": "omnimarket#1"}),
    (_KIND.OPEN_CLAIMS, {"claims_since": "24h"}),
    (_KIND.HOLDS, {"repo": "omnimarket"}),
    (_KIND.HOLDS, {"surface": "a-surface"}),
    (_KIND.INBOX, {"lane": "a-lane", "to": "a-lane"}),
    (_KIND.OPEN_CLAIMS, {"deadline": NOW + timedelta(seconds=60)}),
    (_KIND.OPEN_CLAIMS, {"deadline": _EARLIER}),
    (_KIND.OPEN_CLAIMS, {"requested_at": NOW}),
    (_KIND.OPEN_CLAIMS, {"requested_at": _EARLIER, "max_age_seconds": 61}),
    (_KIND.OPEN_CLAIMS, {"requested_at": _EARLIER, "max_age_seconds": 1}),
    (_KIND.OPEN_CLAIMS, {"requested_at": NOW - timedelta(days=1)}),
    (_KIND.OPEN_CLAIMS, {"max_age_seconds": 1}),
)


@pytest.mark.parametrize("answers", [True, False])
def test_sender_count_counts_each_request_once_whatever_it_asks(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """Every kind and every field a request may carry, answered, expired or failed: one count each."""
    asked = {kind for kind, _ in _REQUESTS}
    carried = {name for _, fields in _REQUESTS for name in fields}
    assert asked == set(_KIND)
    assert carried == set(ModelWorkLedgerQueryRequest.model_fields) - {
        "correlation_id",
        "query",
        "sender",
    }

    def inner(_self: object, _request: ModelWorkLedgerQueryRequest) -> None:
        if not answers:
            raise RuntimeError("the store did not answer")

    monkeypatch.setattr(HandlerWorkLedgerQuery, "handle", inner)
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    with caplog.at_level(logging.INFO):
        for index, (kind, fields) in enumerate(_REQUESTS):
            with contextlib.suppress(RuntimeError):
                member.handle(request(kind, sender=f"asker-{index}", **fields))
        clock.now = NOW + timedelta(seconds=window)
        with contextlib.suppress(RuntimeError):
            _ask(member, sender="next")
    assert [s["counts"] for s in _summaries(caplog)] == [
        {f"asker-{index}": 1 for index in range(len(_REQUESTS))}
    ]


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


def test_sender_count_line_says_which_window_it_covers_in_the_nodes_own_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``since`` is the window's first request, ``until`` the request that closed it."""
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    closed = (NOW + timedelta(seconds=window + 7), NOW + timedelta(seconds=3 * window))
    with caplog.at_level(logging.INFO):
        _ask(member, sender="once")
        _ask(member, sender="busiest")
        _ask(member, sender="busiest")
        clock.now = closed[0]
        _ask(member, sender="second")
        clock.now = closed[1]
        _ask(member, sender="third")
    lines = [r for r in caplog.records if r.getMessage().startswith(PREFIX)]
    assert [r.getMessage() for r in lines] == [
        f"{PREFIX}since={NOW.isoformat()} until={closed[0].isoformat()} total=3 "
        'counts={"busiest": 2, "once": 1}',
        f"{PREFIX}since={closed[0].isoformat()} until={closed[1].isoformat()} total=1 "
        'counts={"second": 1}',
    ]
    assert {(r.name, r.levelno) for r in lines} == {
        ("omnimarket.nodes.node_work_ledger_query_effect", logging.INFO)
    }


def test_sender_count_window_and_bound_are_the_ones_the_contract_declares(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    contract = _contract(tmp_path, {"window_seconds": 5, "max_senders": 2})
    clock = Clock()
    member = _member(clock, contract)
    with caplog.at_level(logging.INFO):
        for sender in ("a", "b", "c", "d", "a"):
            _ask(member, sender=sender)
        clock.now = NOW + timedelta(seconds=4.9)
        _ask(member, sender="b")
        assert _summaries(caplog) == []
        clock.now = NOW + timedelta(seconds=5)
        _ask(member, sender="next")
    assert _summaries(caplog) == [{"total": 6, "counts": {"a": 2, "b": 2, "other": 2}}]


def test_sender_count_of_a_sender_named_other_takes_no_named_place(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    contract = _contract(tmp_path, {"window_seconds": 5, "max_senders": 2})
    clock = Clock()
    member = _member(clock, contract)
    with caplog.at_level(logging.INFO):
        for sender in ("other", "a", "b", "c"):
            _ask(member, sender=sender)
        clock.now = NOW + timedelta(seconds=5)
        _ask(member, sender="next")
    assert _summaries(caplog) == [{"total": 4, "counts": {"other": 2, "a": 1, "b": 1}}]


def test_sender_count_of_requests_served_at_once_loses_and_repeats_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A request that arrives while the line is written waits: one line, counted after it."""
    window = load_sender_count_settings(CONTRACT).window_seconds
    clock = Clock()
    member = _member(clock)
    threads: list[threading.Thread] = []

    class AskWhileTheLineIsWritten(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if threads or not record.getMessage().startswith(PREFIX):
                return
            threads.append(
                threading.Thread(target=_ask, args=(member,), kwargs={"sender": "late"})
            )
            threads[0].start()
            # Long enough to be counted when nothing holds it back.
            threads[0].join(timeout=1.0)

    during = AskWhileTheLineIsWritten()
    logger = logging.getLogger("omnimarket.nodes.node_work_ledger_query_effect")
    logger.addHandler(during)
    try:
        with caplog.at_level(logging.INFO):
            _ask(member, sender="first")
            clock.now = NOW + timedelta(seconds=window)
            _ask(member, sender="second")
            threads[0].join(timeout=30)
            clock.now = NOW + timedelta(seconds=2 * window)
            _ask(member, sender="third")
    finally:
        logger.removeHandler(during)
    assert [s["counts"] for s in _summaries(caplog)] == [
        {"first": 1},
        {"second": 1, "late": 1},
    ]


@pytest.mark.parametrize(
    "section",
    [
        None,
        {"window_seconds": 600},
        {"max_senders": 256},
        {"window_seconds": 0, "max_senders": 256},
        {"window_seconds": float("inf"), "max_senders": 256},
        {"window_seconds": 600, "max_senders": 0},
        {"window_seconds": 600, "max_senders": 256, "window_minutes": 10},
    ],
)
def test_sender_count_settings_that_are_missing_or_unusable_are_refused(
    tmp_path: Path, section: object
) -> None:
    with pytest.raises(ValidationError):
        load_sender_count_settings(_contract(tmp_path, section))


def test_sender_count_settings_of_a_contract_with_no_query_section_are_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "contract.yaml"
    path.write_text("name: other\n")
    with pytest.raises(ValidationError):
        load_sender_count_settings(path)


def test_sender_count_settings_take_the_smallest_window_and_bound(
    tmp_path: Path,
) -> None:
    section = {"window_seconds": 0.5, "max_senders": 1}
    settings = load_sender_count_settings(_contract(tmp_path, section))
    assert settings.model_dump() == section
