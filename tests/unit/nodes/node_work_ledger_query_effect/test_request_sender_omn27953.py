# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger-query request names its sender, and the member's counting line carries it (OMN-27953).

The counting line (OMN-27896) showed 990 unfiltered paged row reads in 10 minutes in bursts of 140 to 195
pages about once a minute, and the request named no caller, so the burst's owner could not be read. The
shared client stamps ``sender`` (the caller's lane or unit name from its environment); the member accepts it,
keeps it to a bounded token that cannot split or forge a log line, and prints it on the counting line.
"""

from __future__ import annotations

import logging

import pytest

from omnimarket.models.work_ledger_query import EnumWorkLedgerQueryKind
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    FakeStateReader,
    claim_entity,
    node,
    request,
)

pytestmark = pytest.mark.unit

LOGGER = (
    "omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query"
)


def _count_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("ledger-query request ")
    ]


def _line_for(caplog: pytest.LogCaptureFixture, **fields: object) -> str:
    with caplog.at_level(logging.INFO, logger=LOGGER):
        node(FakeStateReader((claim_entity(),))).handle(
            request(EnumWorkLedgerQueryKind.OPEN_CLAIMS, **fields)
        )
    (line,) = _count_lines(caplog)
    return line


def test_the_counting_line_names_the_sender(caplog: pytest.LogCaptureFixture) -> None:
    line = _line_for(caplog, sender="ai.omninode.queue-status-tick")
    assert "sender=ai.omninode.queue-status-tick" in line


def test_a_request_with_no_sender_counts_as_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert "sender=none" in _line_for(caplog)


def test_a_sender_cannot_split_or_forge_a_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line = _line_for(caplog, sender="x status=ok\nledger-query request kind=rows")
    assert "\n" not in line
    assert line.count("sender=") == 1
    assert line.count("kind=") == 1


def test_an_overlong_sender_is_cut_to_the_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line = _line_for(caplog, sender="a" * 500)
    token = line.split("sender=")[1].split()[0]
    assert token == "a" * 128


def test_a_sender_that_is_all_separators_is_none_not_a_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert "sender=none" in _line_for(caplog, sender="   ")


def test_the_line_names_which_filters_a_rows_read_carries_and_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line = _line_for(
        caplog,
        sender="lane-dispatch-tick",
        kinds=["MSG"],
        term="labdispatch",
    )
    assert "filters=kinds,term" in line
    assert "MSG" not in line
    assert "labdispatch" not in line


def test_an_unfiltered_read_names_no_filter(caplog: pytest.LogCaptureFixture) -> None:
    assert "filters=none" in _line_for(caplog)
