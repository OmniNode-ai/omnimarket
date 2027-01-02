# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done delivered again after the ticket was reopened is refused (OMN-28761).

The ticket's history lags: neither the first Done nor the reopen stands in it when the
command arrives again, so only the time of last change tells the two apart.
"""

from __future__ import annotations

import pytest

from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
)
from tests.nodes.node_create_ticket.linear_ticket_system_fake import TicketSystem
from tests.nodes.node_create_ticket.test_guarded_done_bound_to_judged_ticket import (
    EXPECTED,
    effect,
    request,
    send,
    system,
    writer,
)

pytestmark = [pytest.mark.unit]

__all__ = ["system"]


def done_then_reopened(system: TicketSystem) -> None:
    """The ticket reads as it did when judged, and the history shows neither move."""
    del system.history[1:]
    system.state_id = "st-review"
    system.touch()


@pytest.mark.parametrize("receiver", ["same", "new"])
def test_a_redelivered_done_is_refused_by_the_handler(
    system: TicketSystem, receiver: str
) -> None:
    first_receiver = writer()
    first = first_receiver.handle(request())
    assert str(first.guarded_answer) == "reads_done"
    done_then_reopened(system)
    again = (first_receiver if receiver == "same" else writer()).handle(request())
    assert (str(again.guarded_answer), again.refusal) == (
        "not_written",
        "done_expected_changed",
    )
    assert len(system.mutations) == 1


@pytest.mark.parametrize("receiver", ["same", "new"])
@pytest.mark.asyncio
async def test_a_redelivered_command_is_refused_and_a_new_judgment_sends_once(
    system: TicketSystem, receiver: str
) -> None:
    write = effect()
    first = await send(write)
    assert isinstance(first, ModelTicketWriteCompleted)
    done_then_reopened(system)
    again = await send(write if receiver == "same" else effect())
    assert isinstance(again, ModelTicketWriteFailed)
    assert (again.reason, str(again.guarded_answer)) == (
        "done_expected_changed",
        "not_written",
    )
    assert len(system.mutations) == 1
    judged_anew = await send(
        write,
        idempotency_key="k-2",
        expected={**EXPECTED, "updated_at": system.updated_at},
    )
    assert isinstance(judged_anew, ModelTicketWriteCompleted)
    assert str(judged_anew.result.guarded_answer) == "reads_done"
    assert len(system.mutations) == 2


@pytest.mark.asyncio
async def test_a_done_without_expected_is_still_answered_from_the_record(
    system: TicketSystem,
) -> None:
    write = effect()
    first = await send(write, expected=None)
    assert isinstance(first, ModelTicketWriteCompleted)
    again = await send(write, expected=None)
    assert isinstance(again, ModelTicketWriteCompleted)
    assert again.replayed
    assert len(system.mutations) == 1
