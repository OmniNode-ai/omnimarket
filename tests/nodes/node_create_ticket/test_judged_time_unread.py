# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A time of last change that was not read sends nothing (OMN-28761)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.models.model_guarded_done import EnumFieldReading
from tests.nodes.node_create_ticket.linear_ticket_system_fake import (
    TICKET,
    UPDATED_AT,
    TicketSystem,
    edit,
)
from tests.nodes.node_create_ticket.test_guarded_done_bound_to_judged_ticket import (
    answer_text,
    not_written,
    request,
    system,
    writer,
)

pytestmark = [pytest.mark.unit]

__all__ = ["system"]


def _missing(body: Any) -> None:
    del body["data"]["issue"]["updatedAt"]


def _null(body: Any) -> None:
    body["data"]["issue"]["updatedAt"] = None


def _blank(body: Any) -> None:
    body["data"]["issue"]["updatedAt"] = "  "


def _named_by_an_error(body: Any) -> None:
    body["errors"] = [{"path": ["issue", "updatedAt"], "message": "no"}]


FAULTS = [_missing, _null, _blank, _named_by_an_error]


@pytest.mark.parametrize("call", ["GetTicketSnapshot", "GetGuardedLastRead"])
@pytest.mark.parametrize("fault", FAULTS)
def test_an_unread_time_sends_nothing(
    system: TicketSystem, call: str, fault: Callable[[Any], None]
) -> None:
    system.spoil[(call, 1)] = edit(fault)
    not_written(system, "done_expected_unread")


@pytest.mark.parametrize("fault", FAULTS)
def test_the_parser_reads_each_fault_as_unread(
    system: TicketSystem, fault: Callable[[Any], None]
) -> None:
    body = json.loads(answer_text())
    whole = writer()._read_judged_fields(json.dumps(body))
    assert whole.updated_at.value == UPDATED_AT
    fault(body)
    seen = writer()._read_judged_fields(json.dumps(body))
    assert seen.updated_at.reading is EnumFieldReading.UNREAD


@pytest.mark.parametrize("fault", [_missing, _null, _blank])
def test_a_judging_read_with_an_unread_time_answers_no_evidence(
    system: TicketSystem, fault: Callable[[Any], None]
) -> None:
    system.spoil[("GetTicketSnapshot", 1)] = edit(fault)
    result = writer().handle(
        request(operation="read", state="", expected=None, judging=True)
    )
    assert result.status == "read"
    assert result.judged is None


def test_an_ordinary_read_never_asks_for_the_time(system: TicketSystem) -> None:
    result = writer().handle(request(operation="read", state="", expected=None))
    assert result.ticket_id == TICKET
    assert result.judged is None
    assert "judged" not in result.model_dump(mode="json")
    assert [("updatedAt" in str(sent["query"])) for sent in system.sent] == [False]


def test_only_the_reads_before_the_write_ask_for_the_time(
    system: TicketSystem,
) -> None:
    result = writer().handle(request())
    assert str(result.guarded_answer) == "reads_done"
    asked = [
        name
        for name, sent in zip(system.calls, system.sent, strict=True)
        # The adapter's own reads inside its update are not the node's queries.
        if name.startswith(("GetTicketSnapshot", "GetGuarded"))
        and "updatedAt" in str(sent["query"])
    ]
    assert asked == ["GetTicketSnapshot", "GetGuardedLastRead"]
    assert system.calls[-1] == "GetTicketSnapshot"
