# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger-query member counts the requests it answers by kind (OMN-27896).

The member did not log point queries, so requests per interval by kind could be read only for
window row reads. One log line per request, naming the kind and the status, makes every kind
countable from the member's own log. The line carries no request values.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerStateEntity,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    FakeStateReader,
    claim_entity,
    hold_entity,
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


@pytest.mark.parametrize(
    ("kind", "entity"),
    [
        (EnumWorkLedgerQueryKind.HOLDS, hold_entity),
        (EnumWorkLedgerQueryKind.OPEN_CLAIMS, claim_entity),
    ],
)
def test_a_point_query_logs_one_counting_line_with_its_kind(
    kind: EnumWorkLedgerQueryKind,
    entity: Callable[[], ModelWorkLedgerStateEntity],
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = node(FakeStateReader((entity(),)))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        handler.handle(request(kind))
    lines = _count_lines(caplog)
    assert len(lines) == 1
    assert f"kind={kind.value}" in lines[0]
    assert "status=ok" in lines[0]


def test_two_kinds_are_told_apart_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=LOGGER):
        node(FakeStateReader((hold_entity(),))).handle(
            request(EnumWorkLedgerQueryKind.HOLDS)
        )
        node(FakeStateReader((claim_entity(),))).handle(
            request(EnumWorkLedgerQueryKind.OPEN_CLAIMS)
        )
    kinds = sorted(line.split("kind=")[1].split()[0] for line in _count_lines(caplog))
    assert kinds == ["holds", "open-claims"]


def test_the_line_names_the_request_shape_and_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = node(FakeStateReader((claim_entity(),)))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        handler.handle(
            request(EnumWorkLedgerQueryKind.OPEN_CLAIMS, lane="some-lane-0001")
        )
    (line,) = _count_lines(caplog)
    assert "scope=lane" in line
    assert "some-lane-0001" not in line
