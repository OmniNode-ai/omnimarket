# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick's ledger read stays under the read node's declared answer bound and reports a failed read command once."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.model_work_ledger_reader import ModelPointAnswer
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_bus import (
    LedgerUnreadError,
    read_window_sources,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_io import (
    load_settings,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.handler_friction_rollup_tick import (
    DEFAULT_OVERLAY,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.models.model_friction_rollup_tick import (
    ModelFrictionRollupTickSettings,
)

NOW = datetime(2026, 9, 26, 12, tzinfo=UTC)
ROW_BYTES = 8000


class BoundedRead:
    """A read node with an answer bound: a page over it is refused in the node's own words, bound and suggested limit included."""

    def __init__(self, total: int, bound: int, *, with_limit: bool = True) -> None:
        self.total = total
        self.bound = bound
        self.with_limit = with_limit
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        assert query.page_size is not None
        start = int(query.cursor or 0)
        count = min(query.page_size, self.total - start)
        would = count * ROW_BYTES
        if would > self.bound:
            fit = self.bound // ROW_BYTES
            advice = f" set limit={fit} or add lane, ticket" if self.with_limit else ""
            return ModelPointAnswer(
                error=(
                    "node-error:node refused the request: the rows answer would be "
                    f"{would} bytes against the bound of {self.bound} bytes ...{advice}"
                )
            )
        end = start + count
        return ModelPointAnswer(
            lines=tuple(
                f"2026-09-26T0{i % 10}:00:00Z | FRICTION | lane=l{i} | row {i}"
                for i in range(start, end)
            ),
            next_cursor=str(end) if end < self.total else None,
        )


def _settings(**changes: object) -> ModelFrictionRollupTickSettings:
    return load_settings(DEFAULT_OVERLAY).model_copy(
        update={
            "ledger_reads": load_settings(DEFAULT_OVERLAY).ledger_reads[:1],
            "ledger_max_pages": 200,
            "bucket_hours": 10_000,
            **changes,
        }
    )


@pytest.mark.parametrize("with_limit", [True, False])
def test_a_page_over_the_answer_bound_is_read_again_smaller_and_the_read_completes(
    with_limit: bool,
) -> None:
    port = BoundedRead(total=500, bound=1_000 * ROW_BYTES // 10, with_limit=with_limit)
    settings = _settings(ledger_page_size=200)
    sources = read_window_sources(settings, now=NOW, argv=[], source=port)
    assert len(sources[0].text.splitlines()) == 500
    refused = [q for q in port.requests if q.page_size and q.page_size > 100]
    assert refused, "the first page is asked at the overlay's size"
    assert port.requests[-1].page_size is not None
    assert port.requests[-1].page_size * ROW_BYTES <= port.bound
    # The refused page is asked again at the same cursor, never skipped.
    assert port.requests[1].cursor == port.requests[0].cursor


def test_the_bound_is_read_from_the_refusal_never_fixed_in_the_tick() -> None:
    for bound_rows in (10, 37):
        port = BoundedRead(total=120, bound=bound_rows * ROW_BYTES)
        sources = read_window_sources(
            _settings(ledger_page_size=200), now=NOW, argv=[], source=port
        )
        assert len(sources[0].text.splitlines()) == 120
        assert port.requests[-1].page_size is not None
        assert port.requests[-1].page_size <= bound_rows


def test_a_bound_under_one_row_is_an_unread_ledger() -> None:
    port = BoundedRead(total=5, bound=ROW_BYTES // 2)
    with pytest.raises(LedgerUnreadError, match="answer bound at page size 1"):
        read_window_sources(
            _settings(ledger_page_size=4), now=NOW, argv=[], source=port
        )


class ExitTwoRead:
    def __init__(self) -> None:
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        return ModelPointAnswer(error="read-command-exit-2")


def test_a_read_command_exit_is_a_typed_failure_asked_once_not_retried() -> None:
    port = ExitTwoRead()
    with pytest.raises(LedgerUnreadError) as caught:
        read_window_sources(_settings(), now=NOW, argv=[], source=port)
    assert getattr(caught.value, "read_command_exit", None) == 2
    assert "page 1 did not answer (read-command-exit-2)" in str(caught.value)
    assert len(port.requests) == 1
