# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read shapes live callers sent are replayed against a new query runtime beside the old one (OMN-28116).

The shapes come from the member's own counting line: reader, window, kind and request flags, never a filter's
value and never a row. A refusal the old runtime does not give stops the proposal and names the reader and window.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerReplayRequest,
    ModelWorkLedgerWindowBoundRefusal,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    handler_work_ledger_query as query_module,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_live_read_replay import (
    HandlerWorkLedgerLiveReadReplay,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    claim_entity,
    node,
    request,
)

pytestmark = pytest.mark.unit

_DAY = 86400


def _line(
    reader: str,
    *,
    kind: str = "rows",
    scope: str = "none",
    filters: str = "since",
    paged: bool = True,
    window_s: object = _DAY,
) -> str:
    window = "" if window_s is None else f" window_s={window_s}"
    return (
        f"2026-12-28 10:26:14 [INFO] x: ledger-query request kind={kind} status=ok "
        f"sender={reader} scope={scope} filters={filters} full=False paged={paged}{window}"
    )


class _Runtime:
    def __init__(self, answer) -> None:
        self.handle = answer


def _gate(old, new) -> HandlerWorkLedgerLiveReadReplay:
    return HandlerWorkLedgerLiveReadReplay(old=_Runtime(old), new=_Runtime(new))


def _shapes(lines: list[str]):
    return _gate(_ok, _ok).shapes(lines)


def _replay(lines: list[str], *, old, new):
    return _gate(old, new).handle(
        ModelWorkLedgerReplayRequest(lines=tuple(lines), now=NOW)
    )


def _ok(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
    return ModelWorkLedgerQueryResult(
        correlation_id=asked.correlation_id,
        query=asked.query,
        window_since=asked.since,
        window_until=NOW,
    )


def _refusing_over(days: int):
    def answer(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        if asked.since is None or NOW - asked.since <= timedelta(days=days):
            return _ok(asked)
        return _ok(asked).model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerWindowBoundRefusal(
                    max_window_days=days, suggestion="ask for a shorter window"
                ),
            }
        )

    return answer


def test_a_refusal_only_the_new_runtime_gives_stops_and_names_reader_and_window() -> (
    None
):
    lines = [
        _line("reader:merge-controller", window_s=10 * _DAY),
        _line("reader:board"),
    ]
    verdict = _replay(lines, old=_refusing_over(31), new=_refusing_over(3))
    assert not verdict.passed
    (found,) = verdict.new_refusals
    assert (found.reader, found.window_s, found.kind, found.code) == (
        "reader:merge-controller",
        10 * _DAY,
        EnumWorkLedgerQueryKind.ROWS,
        "window_over_bound",
    )
    assert "reader:merge-controller" in verdict.reason
    assert f"window_s={10 * _DAY}" in verdict.reason


def test_a_refusal_the_old_runtime_also_gives_does_not_stop() -> None:
    lines = [
        _line("reader:board", window_s=10 * _DAY),
        _line("reader:inbox"),
    ]
    verdict = _replay(lines, old=_refusing_over(3), new=_refusing_over(3))
    assert verdict.passed
    assert not verdict.new_refusals
    assert verdict.replayed == 1


def _errored(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
    return _ok(asked).model_copy(update={"error": "store unreadable"})


def _raising(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
    raise ValueError("unknown field")


def _silent(asked: ModelWorkLedgerQueryRequest) -> None:
    return None


@pytest.mark.parametrize(
    "old", [_errored, _raising, _silent, _refusing_over(0)], ids=lambda f: f.__name__
)
def test_a_read_the_running_runtime_never_answered_is_not_counted_or_passed(
    old,
) -> None:
    asked_of_new: list[ModelWorkLedgerQueryRequest] = []

    def new(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        asked_of_new.append(asked)
        return _ok(asked)

    verdict = _replay([_line("reader:board")], old=old, new=new)
    assert not verdict.passed
    assert verdict.replayed == 0
    assert not asked_of_new
    assert "no read shape was compared" in verdict.reason


@pytest.mark.parametrize(
    ("failing", "code"),
    [(_errored, "error"), (_raising, "raised_ValueError"), (_silent, "no_answer")],
)
def test_a_reader_the_running_runtime_fails_is_named_beside_one_it_answers(
    failing, code: str
) -> None:
    def old(asked: ModelWorkLedgerQueryRequest):
        return failing(asked) if asked.lane else _ok(asked)

    lines = [_line("reader:board"), _line("reader:inbox", scope="lane")]
    verdict = _replay(lines, old=old, new=_ok)
    assert not verdict.passed
    assert verdict.replayed == 1
    assert (
        f"reader=reader:inbox window_s={_DAY} kind=rows was not compared ({code})"
        in verdict.reason
    )


@pytest.mark.parametrize(
    ("failing", "code"),
    [(_errored, "error"), (_raising, "raised_ValueError"), (_silent, "no_answer")],
)
def test_a_window_the_running_runtime_fails_is_named_when_a_shorter_one_compares(
    failing, code: str
) -> None:
    def old(asked: ModelWorkLedgerQueryRequest):
        return failing(asked) if NOW - asked.since > timedelta(days=2) else _ok(asked)

    lines = [_line("reader:board", window_s=s * _DAY) for s in (1, 10)]
    verdict = _replay(lines, old=old, new=_refusing_over(2))
    assert not verdict.passed
    assert verdict.replayed == 1
    assert (
        f"reader=reader:board window_s={10 * _DAY} kind=rows was not compared ({code})"
        in verdict.reason
    )


def test_an_error_answer_or_a_raise_from_the_new_runtime_stops() -> None:
    def errored(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        return _ok(asked).model_copy(update={"error": "store unreadable"})

    def raising(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        raise ValueError("unknown field")

    for new, code in ((errored, "error"), (raising, "raised_ValueError")):
        verdict = _replay([_line("reader:board")], old=_ok, new=new)
        assert not verdict.passed
        assert [r.code for r in verdict.new_refusals] == [code]


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["2026-12-28 10:26:14 [INFO] x: some other line"],
        [_line("reader:board", window_s=None)],
        [_line("reader:board"), _line("reader:old", window_s=None)],
    ],
)
def test_nothing_replayed_or_an_unreadable_window_never_passes(
    lines: list[str],
) -> None:
    verdict = _replay(lines, old=_ok, new=_ok)
    assert not verdict.passed


def test_a_longer_window_the_old_runtime_refuses_does_not_hide_a_shorter_one() -> None:
    lines = [_line("reader:board", window_s=s * _DAY) for s in (1, 10, 40)]
    verdict = _replay(lines, old=_refusing_over(31), new=_refusing_over(3))
    assert [r.window_s for r in verdict.new_refusals] == [10 * _DAY]
    assert verdict.replayed == 1


def test_a_windowed_read_does_not_stand_in_for_the_same_readers_no_since_read() -> None:
    def refusing_no_since(
        asked: ModelWorkLedgerQueryRequest,
    ) -> ModelWorkLedgerQueryResult:
        if asked.since is not None:
            return _ok(asked)
        return _ok(asked).model_copy(
            update={
                "status": "refused",
                "refusal": ModelWorkLedgerWindowBoundRefusal(
                    max_window_days=2, suggestion="ask for a shorter window"
                ),
            }
        )

    lines = [
        _line("reader:board"),
        _line("reader:board", filters="none", window_s="none"),
    ]
    verdict = _replay(lines, old=_ok, new=refusing_no_since)
    assert not verdict.passed
    assert verdict.replayed == 2
    assert [(r.reader, r.window_s, r.code) for r in verdict.new_refusals] == [
        ("reader:board", None, "window_over_bound")
    ]


def test_every_kind_a_live_reader_sends_builds_a_valid_request() -> None:
    seen: list[ModelWorkLedgerQueryRequest] = []

    def record(asked: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        seen.append(asked)
        return _ok(asked)

    lines = [
        _line(
            "r",
            kind=kind.value,
            filters="none"
            if kind
            in (EnumWorkLedgerQueryKind.HOLDS, EnumWorkLedgerQueryKind.OPEN_CLAIMS)
            else "since",
            paged=False,
            window_s="none"
            if kind
            in (EnumWorkLedgerQueryKind.HOLDS, EnumWorkLedgerQueryKind.OPEN_CLAIMS)
            else _DAY,
        )
        for kind in EnumWorkLedgerQueryKind
    ]
    verdict = _replay(lines, old=record, new=_ok)
    assert verdict.unreadable == 0
    assert verdict.replayed == len(EnumWorkLedgerQueryKind)
    assert {r.query for r in seen} == set(EnumWorkLedgerQueryKind)


def test_the_members_counting_line_is_read_back_as_a_shape(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=query_module.__name__):
        node(FakeStateReader((claim_entity(),))).handle(
            request(
                EnumWorkLedgerQueryKind.INBOX,
                lane="lane-x",
                since=NOW - timedelta(hours=2),
                sender="reader:inbox",
            )
        )
    shapes = _shapes([r.getMessage() for r in caplog.records])
    (shape,) = shapes.shapes
    assert (shape.reader, shape.kind, shape.window_s, shape.scope) == (
        "reader:inbox",
        EnumWorkLedgerQueryKind.INBOX,
        7200,
        "lane",
    )
    assert "lane-x" not in shape.model_dump_json()


@pytest.mark.parametrize(
    "kind",
    [
        EnumWorkLedgerQueryKind.INBOX,
        EnumWorkLedgerQueryKind.OPEN_RULINGS,
        EnumWorkLedgerQueryKind.LATEST_STATE,
        EnumWorkLedgerQueryKind.WINDOW_DIGEST,
    ],
)
def test_a_zoned_since_with_an_unzoned_until_is_answered_and_prints_no_window(
    kind: EnumWorkLedgerQueryKind, caplog: pytest.LogCaptureFixture
) -> None:
    asked = request(
        kind,
        lane="lane-x",
        since=NOW - timedelta(hours=2),
        until=NOW.replace(tzinfo=None),
        sender="reader:inbox",
    )
    with caplog.at_level(logging.INFO, logger=query_module.__name__):
        answer = node(FakeStateReader((claim_entity(),))).handle(asked)
    if kind is EnumWorkLedgerQueryKind.INBOX:
        assert answer.status == "ok"
    (counted,) = [
        r.getMessage()
        for r in caplog.records
        if "ledger-query request kind=" in r.getMessage()
    ]
    assert counted.endswith("window_s=none")


@pytest.mark.parametrize(
    ("asked_window", "printed"),
    [
        ({}, "window_s=none"),
        ({"since": NOW.replace(tzinfo=None) - timedelta(hours=2)}, "window_s=none"),
        ({"since": NOW + timedelta(hours=1)}, "window_s=0"),
    ],
    ids=["no-since", "unzoned-since", "since-after-until"],
)
def test_the_counting_line_prints_a_window_length_only_when_there_is_one(
    asked_window: dict[str, object], printed: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=query_module.__name__):
        node(FakeStateReader((claim_entity(),))).handle(
            request(EnumWorkLedgerQueryKind.INBOX, lane="lane-x", **asked_window)
        )
    (counted,) = [
        r.getMessage()
        for r in caplog.records
        if "ledger-query request kind=" in r.getMessage()
    ]
    assert counted.endswith(printed)


def test_the_replays_own_requests_are_not_read_as_live_callers() -> None:
    assert not _shapes([_line("replay-gate")]).shapes
