# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A send refused on its pinned host is sent again without the pin, with the same checked brief (OMN-28857)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    SubprocessLanePlacer,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelPlaceOutcome,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.handler_item_owner_dispatch import (
    HandlerItemOwnerDispatch,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.models import (
    EnumOwnerSkip,
    ModelItemOwnerRequest,
)
from tests.unit.nodes.node_item_owner_dispatch_effect.test_item_owner_dispatch import (
    BLOCKED,
    OVERLAY,
    T0,
    ClaimingPlacer,
    Clock,
    _handler,
    _owned_rows,
)

pytestmark = pytest.mark.unit


class RefusingPlacer(ClaimingPlacer):
    """Refuses every pinned send with ``exit_code``; ``refuse_all`` refuses the unpinned one too."""

    def __init__(
        self,
        ledger: InMemoryLedger,
        clock: Clock,
        *,
        exit_code: int = 75,
        queued: bool = False,
        refuse_all: bool = False,
    ) -> None:
        super().__init__(ledger, clock)
        self.sent: list[tuple[str, ...]] = []
        self.exit_code, self.queued, self.refuse_all = exit_code, queued, refuse_all

    def place(self, argv: tuple[str, ...]) -> ModelPlaceOutcome:
        self.sent.append(argv)
        if self.refuse_all or "--host" in argv or "--host=h1" in argv:
            return ModelPlaceOutcome(
                started=False,
                detail=f"runner exited {self.exit_code}",
                exit_code=self.exit_code,
                queued=self.queued,
            )
        return super().place(argv)


def _run(
    placer: RefusingPlacer,
    ledger: InMemoryLedger,
    clock: Clock,
    pin: tuple[str, ...],
) -> HandlerItemOwnerDispatch:
    handler = _handler(ledger, clock, placer)
    dispatch = OVERLAY.dispatch.model_copy(
        update={"extra_args": (*OVERLAY.dispatch.extra_args, *pin)}
    )
    handler._overlay = OVERLAY.model_copy(update={"dispatch": dispatch})
    return handler


def _fixture(
    *, exit_code: int = 75, queued: bool = False, refuse_all: bool = False
) -> tuple[InMemoryLedger, Clock, RefusingPlacer]:
    ledger, clock = InMemoryLedger(), Clock(T0)
    ledger.append(BLOCKED)
    placer = RefusingPlacer(
        ledger, clock, exit_code=exit_code, queued=queued, refuse_all=refuse_all
    )
    return ledger, clock, placer


@pytest.mark.parametrize("pin", [("--host", "h1"), ("--host=h1",)])
def test_pinned_refused_send_goes_again_without_the_pin(pin: tuple[str, ...]) -> None:
    ledger, clock, placer = _fixture()
    result = _run(placer, ledger, clock, pin).handle(ModelItemOwnerRequest(run_id="r1"))

    assert [p.started for p in result.placed] == [True]
    assert len(placer.sent) == 2
    first, second = placer.sent
    assert second == tuple(arg for arg in first if arg not in pin)
    assert second[second.index("--brief") + 1] == first[first.index("--brief") + 1]
    assert len(_owned_rows(ledger)) == 1
    assert "without the pin" in result.placed[0].detail


@pytest.mark.parametrize(
    ("kwargs", "pin", "sends"),
    [
        ({"exit_code": 2}, ("--host", "h1"), 1),
        ({"queued": True}, ("--host", "h1"), 1),
        ({"refuse_all": True}, (), 1),
        ({"refuse_all": True}, ("--host", "h1"), 2),
    ],
    ids=["other-refusal", "queued-by-runner", "no-pin", "no-host-anywhere"],
)
def test_pinned_resend_is_once_and_only_for_an_unqueued_no_host(
    kwargs: dict[str, Any], pin: tuple[str, ...], sends: int
) -> None:
    ledger, clock, placer = _fixture(**kwargs)
    result = _run(placer, ledger, clock, pin).handle(ModelItemOwnerRequest(run_id="r1"))

    assert len(placer.sent) == sends
    assert [p.skip for p in result.placed] == [EnumOwnerSkip.PLACEMENT_FAILED]
    assert _owned_rows(ledger) == []


@pytest.mark.parametrize("queued", [False, True])
def test_pinned_refusal_facts_come_from_this_run_of_the_runner(
    tmp_path: Path, queued: bool
) -> None:
    placer = SubprocessLanePlacer(30.0, tmp_path)
    # An earlier attempt of the same lane left a queued line in the same log.
    (tmp_path / "own-1-dispatch.log").write_text("REMOTE-LANE-QUEUED lane=own-1\n")
    line = "REMOTE-LANE-QUEUED lane=own-1" if queued else "REMOTE-LANE-NO-HOST"
    script = f"print({line!r}); raise SystemExit(75)"

    outcome = placer.place((sys.executable, "-c", script, "--lane", "own-1"))

    assert (outcome.started, outcome.exit_code, outcome.queued) == (False, 75, queued)
