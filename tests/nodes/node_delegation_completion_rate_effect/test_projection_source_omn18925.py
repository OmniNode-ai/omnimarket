# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: the day's count of failures without a clear reason is read over the projection API.

The planted exposure answers as the real one does: the newest page, or the rows next above a cursor, each newest first. The
rows are placed so that a missed page, a superseded version of a run or a run without words each changes the count.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest

from omnimarket.nodes.node_delegation_completion_rate_effect.adapters.events_source import (
    ProjectionApiEventSource,
    SshPostgresEventSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.handlers.handler_delegation_completion_rate_run import (
    HandlerDelegationCompletionRateRun,
    load_decisions_exposure,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.overlay import (
    ModelDelegationRateEffectOverlay,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.runtime_delegation_rate import (
    build_source,
)
from tests.nodes.node_delegation_completion_rate_compute.completion_rate_support import (
    NOW,
    overlay,
)
from tests.nodes.node_delegation_completion_rate_effect.rate_run_support import (
    command,
    effect_overlay,
)

pytestmark = pytest.mark.unit

DAY_SECONDS = 86400
PAGE = 500


def row(
    cursor: int, *, minutes_ago: float, run_id: str | None = None, **changed: Any
) -> dict[str, Any]:
    at = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {
        "correlation_id": run_id or f"run-{cursor}",
        "projection_cursor": cursor,
        "created_at": at,
        "written_at": at,
        "data_source": "real",
        "terminal_ok": True,
        "quality_gate_passed": True,
        "answering_backend": "local-heavy-reasoning",
        "terminal_failure_cause": None,
        "quality_gate_detail": None,
        **changed,
    }


def failed(cursor: int, *, cause: str | None, words: str | None) -> dict[str, Any]:
    return row(
        cursor,
        minutes_ago=(3000 - cursor) * 0.6,
        run_id=f"failed-{cursor}",
        terminal_ok=False,
        terminal_failure_cause=cause,
        quality_gate_detail=words,
    )


def exposure(rows: list[dict[str, Any]]) -> Callable[[httpx.Request], httpx.Response]:
    ordered = sorted(rows, key=lambda r: r["projection_cursor"])

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/projection/{load_decisions_exposure()}"
        assert request.url.params["tenant"] == "tenant-1"
        since = request.url.params.get("since")
        page = (
            ordered[::-1][:PAGE]
            if since is None
            else [r for r in ordered if r["projection_cursor"] > int(since)][:PAGE]
        )
        newest_first = sorted(page, key=lambda r: -r["projection_cursor"])
        return httpx.Response(200, json={"rows": newest_first})

    return answer


def source(
    answer: Callable[[httpx.Request], httpx.Response],
    *,
    max_pages: int = 40,
    url_reader: Callable[[], str] = lambda: "http://projection.example",
) -> ProjectionApiEventSource:
    return ProjectionApiEventSource(
        url_reader=url_reader,
        exposure=load_decisions_exposure(),
        tenant="tenant-1",
        timeout_seconds=5,
        max_pages=max_pages,
        clock=lambda: NOW,
        transport=httpx.MockTransport(answer),
    )


def planted() -> list[dict[str, Any]]:
    """3000 rows 36 seconds apart (30 hours): the newest 2400 are in the day, spread over five pages."""
    rows = {n: row(n, minutes_ago=(3000 - n) * 0.6) for n in range(1, 3001)}
    rows[100] = failed(100, cause=None, words=None)  # older than the day
    rows[700] = failed(700, cause=None, words="connection reset")
    rows[1500] = failed(1500, cause="timeout", words="  ")
    rows[2000] = failed(2000, cause="timeout", words="no answer in 300 s")
    # The first version of a run that has since ended well.
    rows[1000] = row(1000, minutes_ago=1200, run_id="ended-later", terminal_ok=None)
    rows[2900] = row(2900, minutes_ago=60, run_id="ended-later")
    return list(rows.values())


def test_the_day_is_read_over_every_page_and_counts_the_unclear_failures() -> None:
    result = HandlerDelegationCompletionRateRun(
        rate_overlay=overlay(
            day={
                "window_seconds": DAY_SECONDS,
                "unfinished_share_below": 0.02,
                "max_failures_without_reason": 0,
            }
        ),
        source=source(exposure(planted())),
        appender=None,
        clock=lambda: NOW,
    ).handle(command(write=False))
    assert result.failures_without_reason == 2
    assert result.failures_without_reason_ids == ("failed-700", "failed-1500")
    assert result.unfinished_share == pytest.approx(3 / 2399)


def test_each_run_in_the_window_is_read_once_at_its_newest_version() -> None:
    read = source(exposure(planted())).read(DAY_SECONDS)
    assert read.error is None
    ids = [event.correlation_id for event in read.events]
    assert len(ids) == len(set(ids)) == 2399
    assert [
        e.terminal_ok for e in read.events if e.correlation_id == "ended-later"
    ] == [True]


def test_an_empty_exposure_is_a_read_with_no_rows() -> None:
    read = source(exposure([])).read(DAY_SECONDS)
    assert (read.now, read.events, read.error) == (NOW, (), None)


def test_a_window_the_page_bound_does_not_cover_is_not_a_reading() -> None:
    read = source(exposure(planted()), max_pages=3).read(DAY_SECONDS)
    assert (read.events, read.error) == ((), "projection-window-not-covered")


def _raises(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        raise exc

    return answer


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (lambda _request: httpx.Response(503), "rows-read-http-503"),
        (
            lambda _request: httpx.Response(200, text="not json"),
            "rows-answer-malformed",
        ),
        (lambda _request: httpx.Response(200, json={}), "rows-answer-malformed"),
        (
            lambda _request: httpx.Response(200, json={"rows": [{"a": 1}]}),
            "rows-answer-malformed",
        ),
        (_raises(httpx.ReadTimeout("")), "rows-read-timeout"),
        (_raises(httpx.ConnectError("")), "rows-read-unreachable-ConnectError"),
    ],
)
def test_an_unread_exposure_names_why_and_gives_no_rows(
    answer: Callable[[httpx.Request], httpx.Response], error: str
) -> None:
    read = source(answer).read(DAY_SECONDS)
    assert (read.now, read.events, read.error) == (None, (), error)


def test_an_unread_address_names_why() -> None:
    def no_address() -> str:
        raise LookupError("no setting")

    read = source(exposure([]), url_reader=no_address).read(DAY_SECONDS)
    assert read.error == "projection-address-unread-LookupError"


def test_the_overlay_chooses_the_source() -> None:
    ssh = effect_overlay()
    projected = ModelDelegationRateEffectOverlay.model_validate(
        {
            **ssh.model_dump(),
            "projection": {
                "tenant": "tenant-1",
                "timeout_seconds": 30,
                "max_pages": 40,
            },
        }
    )
    assert isinstance(build_source(ssh, {}), SshPostgresEventSource)
    assert isinstance(build_source(projected, {}), ProjectionApiEventSource)
