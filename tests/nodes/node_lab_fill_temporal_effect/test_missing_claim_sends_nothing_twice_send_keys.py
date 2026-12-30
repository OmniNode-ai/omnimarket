# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: an open send keeps its own ticket and pull request busy, whatever its line reads now.

Through the real plan and launch over the store in memory, with a stop after each write of the sending pass.
"""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    FIT,
    PLACED,
    _Lab,
)

pytestmark = pytest.mark.unit

_SENT_PR = "omnimarket#5"
_NEW_PR = "omnimarket#9"


def _line(lane: str, ticket: int, pr: str = "-") -> str:
    return (
        f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t{pr}\tfix it{FIT.format(n=ticket)}"
        "\tsonnet\n"
    )


def _second(lane: str, ticket: int, pr: str) -> str:
    return _line(lane, ticket, pr).replace(
        "\tsonnet", f"\\nsecond-lane-pr={pr}\tsonnet"
    )


class _StoppedError(Exception):
    pass


class _StoppingStore(InMemoryFloorStateStore):
    """Takes ``left`` more writes and then stops the program; None never stops."""

    left: int | None = None

    def compare_and_set(self, *args: Any, **kwargs: Any) -> bool:
        if self.left is not None:
            if self.left == 0:
                raise _StoppedError
            self.left -= 1
        return super().compare_and_set(*args, **kwargs)


def _lab(stop_after: int | None = None) -> tuple[_Lab, _StoppingStore]:
    lab = _Lab(("q-a", 1))
    store = _StoppingStore()
    lab.queue._store = store
    lab.queue.enqueue_documents(lane_queue.read_lines(_line("q-a", 1, _SENT_PR)))
    store.left = stop_after
    return lab, store


def _others(lab: _Lab) -> None:
    lab.queue.enqueue_documents(
        lane_queue.read_lines(
            _line("q-same-ticket", 1)
            + _second("q-sent-pr", 7, _SENT_PR)
            + _second("q-new-pr", 8, _NEW_PR)
            + _line("q-new-ticket", 2)
        )
    )


def _reload(lab: _Lab, how: str) -> None:
    """Load q-a again while its send is open: a new ticket and pull request, or a text the check now refuses."""
    text = _line("q-a", 2, _NEW_PR) if how == "changed" else "q-a\tOMN-2\n"
    lab.queue.put_document("q-a", text.rstrip("\n"))


@pytest.mark.parametrize("answer", [PLACED, None], ids=["placed", "unsettled"])
@pytest.mark.parametrize("how", ["changed", "refused-by-the-check"])
def test_missing_claim_sends_nothing_twice_and_the_send_keeps_its_ticket_and_request(
    answer: tuple[int, str] | None, how: str
) -> None:
    lab, _ = _lab()
    lab.answer = answer
    lab.run("run-1")
    _reload(lab, how)
    _others(lab)
    lab.answer = PLACED
    lab.at(1200).read("run-2", room=10)
    assert sorted(lab.sent[1:]) == ["q-new-pr", "q-new-ticket"]


@pytest.mark.parametrize("stop_after", range(8))
def test_missing_claim_sends_nothing_twice_and_a_stop_loses_no_key_of_a_send(
    stop_after: int,
) -> None:
    lab, store = _lab(stop_after)
    with contextlib.suppress(_StoppedError):
        lab.run("run-1")
    store.left = None
    sent_first = list(lab.sent)
    sent_recorded = bool(lab.row().get("started_at"))
    _reload(lab, "changed")
    _others(lab)
    lab.at(1200).read("run-2", room=10)
    later = lab.sent[len(sent_first) :]
    if sent_recorded:
        assert "q-same-ticket" not in later
        assert "q-sent-pr" not in later
    else:
        assert sent_first == []


def test_missing_claim_sends_nothing_twice_and_a_resolved_send_frees_its_keys() -> None:
    lab, _ = _lab()
    lab.run("run-1")
    _reload(lab, "changed")
    _others(lab)
    lab.queue.settle_start("q-a", 1, "started")
    lab.at(1200).read("run-2", room=10)
    assert "q-same-ticket" in lab.sent
    assert "q-sent-pr" in lab.sent
