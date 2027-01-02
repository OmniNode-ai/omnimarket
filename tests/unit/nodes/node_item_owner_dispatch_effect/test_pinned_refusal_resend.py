# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A send refused on its pinned host goes again without the pin only when no copy of the first order can still start.

The resend follows the runner's own no-host line of that very attempt; exit code 75 alone never resends (OMN-28857).
"""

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
    _no_host_unheld,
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
    """Refuses every pinned send; ``refuse_all`` refuses the unpinned one too."""

    def __init__(
        self,
        ledger: InMemoryLedger,
        clock: Clock,
        *,
        no_host_unheld: bool = True,
        refuse_all: bool = False,
    ) -> None:
        super().__init__(ledger, clock)
        self.sent: list[tuple[str, ...]] = []
        self.no_host_unheld, self.refuse_all = no_host_unheld, refuse_all

    def place(self, argv: tuple[str, ...]) -> ModelPlaceOutcome:
        self.sent.append(argv)
        if self.refuse_all or "--host" in argv or "--host=h1" in argv:
            return ModelPlaceOutcome(
                started=False,
                detail="runner exited 75",
                exit_code=75,
                said=NO_HOST if self.no_host_unheld else "",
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
    *, no_host_unheld: bool = True, refuse_all: bool = False
) -> tuple[InMemoryLedger, Clock, RefusingPlacer]:
    ledger, clock = InMemoryLedger(), Clock(T0)
    ledger.append(BLOCKED)
    placer = RefusingPlacer(
        ledger, clock, no_host_unheld=no_host_unheld, refuse_all=refuse_all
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
        ({"no_host_unheld": False}, ("--host", "h1"), 1),
        ({"refuse_all": True}, (), 1),
        ({"refuse_all": True}, ("--host", "h1"), 2),
    ],
    ids=["refusal-not-proven-unheld", "no-pin", "no-host-anywhere"],
)
def test_pinned_resend_is_once_and_only_for_an_unheld_no_host(
    kwargs: dict[str, Any], pin: tuple[str, ...], sends: int
) -> None:
    ledger, clock, placer = _fixture(**kwargs)
    result = _run(placer, ledger, clock, pin).handle(ModelItemOwnerRequest(run_id="r1"))

    assert len(placer.sent) == sends
    assert [p.skip for p in result.placed] == [EnumOwnerSkip.PLACEMENT_FAILED]
    assert _owned_rows(ledger) == []


NO_HOST = "REMOTE-LANE-NO-HOST no host with a free lane slot"
ENDED = "FAILED remote-lane lane=own-1 host=none status={} exit=75"
#: What the runner prints on each path that ends with exit 75, and how often the order is then sent.
TRANSCRIPTS = {
    "no-host-nothing-stored": ([NO_HOST, ENDED.format("no-host")], 2),
    "no-host-queue-unwritten": (
        [NO_HOST, "REMOTE-LANE-QUEUE-UNWRITTEN lane=own-1: disk full"],
        2,
    ),
    "exit-code-alone": ([], 1),
    "node-unavailable": (
        [
            "REMOTE-LANE-NODE-UNAVAILABLE decision=placement no answer",
            ENDED.format("node-unavailable"),
        ],
        1,
    ),
    "watcher-state-unavailable": ([ENDED.format("watcher-state-unavailable")], 1),
    "no-host-words-inside-another-line": (
        ["brief says: REMOTE-LANE-NO-HOST is printed on a refusal"],
        1,
    ),
    "queued-by-runner": (
        [NO_HOST, "REMOTE-LANE-QUEUED lane=own-1 depth=1 attempts=1"],
        1,
    ),
    "runner-on-a-lab-host": (
        [NO_HOST, "REMOTE-LANE-NOT-QUEUED lane=own-1: no entry was queued here"],
        1,
    ),
    # The 2027-01-02T03:07:35Z double start: the launching host hands the order to a runner on a lab host, reads
    # its receipt as no-host, and later queues that mirrored receipt itself. A resend here gives two live copies.
    "double-start-mirrored-receipt": (
        [
            "REMOTE-LANE-HOST-RUNNER lane=own-1 host=h1 receipt=h1:r.json",
            "PLACEMENT lane=own-1 status=no-host reason=no free slot receipt=h1:r.json",
        ],
        1,
    ),
    "host-runner-with-a-no-host-line": (
        ["REMOTE-LANE-HOST-RUNNER lane=own-1 host=h1 receipt=h1:r.json", NO_HOST],
        1,
    ),
}


def _stand_in_runner(tmp_path: Path, lines: list[str]) -> Path:
    """A runner that prints ``lines`` and exits 75 while pinned, exits 0 without the pin, and records each send."""
    script = tmp_path / "runner.py"
    script.write_text(
        "import sys\n"
        f"open({str(tmp_path / 'sends')!r}, 'a').write('x')\n"
        "if '--host' not in sys.argv:\n"
        "    raise SystemExit(0)\n"
        f"for line in {lines!r}:\n"
        "    print(line)\n"
        "raise SystemExit(75)\n"
    )
    return script


@pytest.mark.parametrize(
    ("lines", "sends"), list(TRANSCRIPTS.values()), ids=list(TRANSCRIPTS)
)
def test_pinned_resend_follows_the_runner_own_lines(
    tmp_path: Path, lines: list[str], sends: int
) -> None:
    ledger, clock, _ = _fixture()
    handler = _handler(ledger, clock, SubprocessLanePlacer(30.0, tmp_path / "logs"))
    dispatch = OVERLAY.dispatch.model_copy(
        update={
            "interpreter": sys.executable,
            "extra_args": (*OVERLAY.dispatch.extra_args, "--host", "h1"),
        }
    )
    handler._overlay = OVERLAY.model_copy(update={"dispatch": dispatch})
    handler._runner_path = str(_stand_in_runner(tmp_path, lines))

    handler.handle(ModelItemOwnerRequest(run_id="r1"))

    assert (tmp_path / "sends").read_text() == "x" * sends


def test_no_host_line_of_an_earlier_attempt_is_not_this_one(tmp_path: Path) -> None:
    placer = SubprocessLanePlacer(30.0, tmp_path)
    (tmp_path / "own-1-dispatch.log").write_text(f"{NO_HOST}\n")

    outcome = placer.place(
        (sys.executable, "-c", "raise SystemExit(75)", "--lane", "own-1")
    )

    assert (outcome.started, _no_host_unheld(outcome)) == (False, False)


def test_no_host_line_without_exit_75_does_not_resend(tmp_path: Path) -> None:
    placer = SubprocessLanePlacer(30.0, tmp_path)
    script = f"print({NO_HOST!r}); raise SystemExit(2)"

    outcome = placer.place((sys.executable, "-c", script, "--lane", "own-1"))

    assert (outcome.started, _no_host_unheld(outcome)) == (False, False)
