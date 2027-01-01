# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run whose entry in the list of open runs was lost is found from the stored run state (OMN-28637).

The loop runs over ``LoopBus``: the reducer is wired to its row as the runtime wires ``state_io``, and a lost
write stores nothing and is not delivered again.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
    EnumRunOutcome,
    ModelGenerationEnded,
    ModelGenerationRow,
    ModelGenerationRunRequest,
    ModelTestRunRequest,
    job_key_of,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus, tick
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RUN_ID,
    contract_data,
    request_for,
    run_request,
    run_tests,
)


def _serve(bus: LoopBus, out: list[Any]) -> list[Any]:
    """Run every test command; model calls are left unanswered, so only ticks move the run."""
    sent: list[Any] = []
    queue = list(out)
    while queue:
        message = queue.pop(0)
        sent.append(message)
        if isinstance(message, ModelTestRunRequest):
            queue.extend(bus.deliver(run_tests(message)))
    return sent


def _listed(bus: LoopBus) -> tuple[UUID, ...]:
    if OPEN_RUNS_KEY not in bus.rows:
        return ()
    return ModelGenerationRow.model_validate_json(bus.rows[OPEN_RUNS_KEY]).open_runs


def _ends(sent: list[Any]) -> list[ModelGenerationEnded]:
    return [m for m in sent if isinstance(m, ModelGenerationEnded)]


def _ticks(bus: LoopBus, first: int, count: int) -> list[Any]:
    sent: list[Any] = []
    for index in range(first, first + count):
        sent.extend(_serve(bus, bus.deliver(tick(AT, index))))
    return sent


def _started_and_unlisted(
    bus: LoopBus, request: ModelGenerationRunRequest
) -> list[Any]:
    """Start a run whose every listing fails until the model calls are out."""
    bus.lose_writes = [OPEN_RUNS_KEY] * 100
    sent = _serve(bus, bus.deliver(request))
    bus.lose_writes = []
    assert request.correlation_id not in _listed(bus)
    assert any(isinstance(m, ModelDelegationRequest) for m in sent)
    return sent


def test_lost_first_index_entry_is_found_by_the_next_tick_and_the_run_ends_once() -> (
    None
):
    bus = LoopBus()
    first = _started_and_unlisted(bus, run_request())

    one = _serve(bus, bus.deliver(tick(AT, 0)))

    assert _listed(bus) == (RUN_ID,)
    assert not [m for m in one if isinstance(m, ModelDelegationRequest)]
    rest = _ticks(bus, 1, 12)
    (end,) = _ends([*first, *one, *rest])
    assert end.outcome is EnumRunOutcome.UNSERVED
    assert _listed(bus) == ()


def test_lost_first_index_entry_sends_no_request_of_another_run_again() -> None:
    bus = LoopBus()
    other = run_request().model_copy(update={"correlation_id": UUID(int=7 << 100)})
    others = _serve(bus, bus.deliver(other))
    _started_and_unlisted(bus, run_request())

    found = _serve(bus, bus.deliver(tick(AT, 0)))

    assert set(_listed(bus)) == {RUN_ID, other.correlation_id}
    assert not [m for m in found if isinstance(m, ModelDelegationRequest)]
    ids = [
        m.correlation_id
        for m in [*others, *found]
        if isinstance(m, ModelDelegationRequest)
    ]
    assert len(ids) == len(set(ids))


def test_lost_first_index_entry_never_lists_or_opens_an_ended_run_again() -> None:
    bus = LoopBus()
    sent = _started_and_unlisted(bus, run_request())
    sent += _ticks(bus, 0, 12)
    (end,) = _ends(sent)
    closed = bus.rows[job_key_of(RUN_ID)]
    bus.writes.clear()

    later = _ticks(bus, 12, 5)

    assert later == []
    assert _listed(bus) == ()
    assert bus.writes == []
    assert bus.rows[job_key_of(RUN_ID)] == closed
    assert end.run_id == RUN_ID


def test_lost_first_index_entry_is_searched_a_page_per_tick_from_a_stored_position() -> (
    None
):
    """Nine runs and a page of three: no tick reads more than the page, and the lost run is still found."""
    bus = LoopBus(page_size=3)
    others = [
        run_request().model_copy(update={"correlation_id": UUID(int=n << 100)})
        for n in range(1, 9)
    ]
    for request in others:
        _serve(bus, bus.deliver(request))
    bus.lose_writes = [OPEN_RUNS_KEY] * 100
    lost = run_request().model_copy(update={"correlation_id": UUID(int=15 << 100)})
    _serve(bus, bus.deliver(lost))
    bus.lose_writes = []
    bus.reads.clear()

    positions = []
    for _ in range(4):
        # Ticks at one moment: the runs are neither aged nor ended.
        bus.deliver(tick(AT, 0))
        positions.append(
            ModelGenerationRow.model_validate_json(bus.rows[OPEN_RUNS_KEY]).page_after
        )

    assert max(bus.reads) <= 3
    assert len(bus.reads) == 4
    assert len(set(positions)) > 1
    assert lost.correlation_id in _listed(bus)


def test_lost_first_index_entry_of_a_run_whose_state_was_never_written_stays_unknown() -> (
    None
):
    """Nothing was accepted: the sender of the command gets no event, and no tick makes one."""
    bus = LoopBus()
    bus.lose_writes = [job_key_of(RUN_ID)]

    assert bus.deliver(run_request()) == []
    assert _ticks(bus, 0, 3) == []
    assert bus.rows == {}


# The row of a run is keyed by the first 24 hex digits of its id.
_SAME_KEY = UUID(hex=RUN_ID.hex[:24] + "ffffffff")


@pytest.mark.parametrize("closed", [False, True], ids=["open", "ended"])
def test_lost_first_index_entry_never_takes_another_job_for_a_repeat(
    closed: bool,
) -> None:
    bus = LoopBus()
    _serve(bus, bus.deliver(run_request()))
    if closed:
        _ticks(bus, 0, 12)
    stored = bus.rows[job_key_of(RUN_ID)]
    listed = _listed(bus)
    changed = contract_data()
    changed["task"] = "A shop prices a basket and prints its receipt."

    same_key = bus.deliver(
        run_request().model_copy(update={"correlation_id": _SAME_KEY})
    )
    other_contract = bus.deliver(request_for(changed))
    repeat = bus.deliver(run_request())

    (first,) = _ends(same_key)
    assert first.run_id == _SAME_KEY
    assert first.outcome is EnumRunOutcome.REFUSED
    assert str(RUN_ID) in first.error
    (second,) = _ends(other_contract)
    assert second.run_id == RUN_ID
    assert second.outcome is EnumRunOutcome.REFUSED
    assert "another contract" in second.error
    assert repeat == []
    assert bus.rows[job_key_of(RUN_ID)] == stored
    assert _listed(bus) == listed
