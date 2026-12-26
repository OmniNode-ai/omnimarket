# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A rows read that fails once is asked again, and a failed session names its error (OMN-24239).

Only the parts of a long window were asked a second time, so one slow read of a named range made
the range unreadable. The reason cell also began with the session words, so a caller that keeps
the first 60 characters lost the name of the error.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.handlers.handler_work_ledger_reader import (
    failure_reason,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import NOW
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_parts_omn24239 import (
    ROWS,
    WindowedStore,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    reader,
    rows_request,
)

pytestmark = pytest.mark.unit

RANGES = {
    "range": {
        "window_hours": None,
        "since": NOW - timedelta(hours=168),
        "until": NOW - timedelta(hours=72),
    },
    "open-range": {"window_hours": None, "since": NOW - timedelta(hours=168)},
    "window": {"window_hours": 168},
}


@pytest.mark.parametrize("named", RANGES.values(), ids=RANGES.keys())
def test_a_rows_read_that_fails_once_is_asked_again(named: dict[str, object]) -> None:
    store = WindowedStore(fail=(1,))
    result = reader(store).handle(rows_request(**named))

    assert result.status is EnumReaderStatus.OK
    assert result.lines
    assert set(result.lines) <= {line for _, line in ROWS}
    # a closed range is followed by one freshness probe, which carries a limit
    first, second = (q for q in store.requests if q.limit is None)
    assert (first.since, first.until) == (second.since, second.until)


@pytest.mark.parametrize("named", RANGES.values(), ids=RANGES.keys())
def test_a_rows_read_that_fails_every_attempt_is_unreadable(
    named: dict[str, object],
) -> None:
    store = WindowedStore(fail=(1, 2))
    result = reader(store).handle(rows_request(**named))

    assert result.status is EnumReaderStatus.UNREADABLE
    assert result.lines == ()
    # the overlay's rows_part_attempts is 2: no third ask
    assert len(store.requests) == 2


@pytest.mark.parametrize(
    "error_class",
    [
        "TimeoutError",
        "KafkaConnectionError",
        "DelegateLaneSelectionError",
        "UnsupportedCompressionTypeError",
    ],
)
def test_a_failed_session_names_its_error_class_first(error_class: str) -> None:
    reason = failure_reason(
        f"bus-session-failed:{error_class}:the broker did not answer"
    )

    assert error_class.lower() in reason[:60]
    assert "bus-session-failed" in reason
    assert reason.startswith("node-read-failed-")
    assert reason.startswith("node-read-failed-timeout-") == (
        error_class == "TimeoutError"
    )


@pytest.mark.parametrize(
    "error",
    [
        "node-error:node refused the request: missing table",
        "bus-session-failed:WorkLedgerQueryError:Ledger node refused the request: no index",
        "node-error:projection unavailable",
    ],
)
def test_an_error_the_node_answered_is_not_asked_again(error: str) -> None:
    class Answers:
        calls = 0

        def read(self, query: ModelPointQuery) -> ModelPointAnswer:
            self.calls += 1
            return ModelPointAnswer(error=error)

    node = Answers()
    result = reader(node).handle(rows_request(window_hours=168))

    assert result.status is EnumReaderStatus.UNREADABLE
    assert node.calls == 1
