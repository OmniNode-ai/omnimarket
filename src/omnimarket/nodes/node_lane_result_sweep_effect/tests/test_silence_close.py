# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane result sweep closes a CLAIM whose lane has written no row for the silence limit.

Recorded shape (five whys 2026-12-17): a lane that ends without its own TERMINAL leaves its CLAIM
open for good. The pass reads CLAIM, TERMINAL and every other row type from the ledger alone and
appends one TERMINAL, naming the dead lane and the CLAIM it closes. The silence limit, the look-back
and the per-run cap come only from the sweep overlay.
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from pathlib import Path
from typing import Any

import omnimarket.nodes.node_lane_result_sweep_effect as node_package
import omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep as handler_module
from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.handlers.ledger_row_grammar import (
    GOVERNED_LEDGER_NAMES,
    refusal_for_payload,
    refusal_for_state,
)
from omnimarket.models.model_lane_result_sweep import (
    ModelLaneResultSweepCommand,
    ModelLaneResultSweepResult,
)
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep import (
    HandlerLaneResultSweep,
)
from omnimarket.nodes.node_lane_result_sweep_effect.receipts import NoLaneRunReceipts
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import (
    SWEEP_AT,
    claim,
    overlay,
    stamp,
)

HOUR = timedelta(hours=1)
TICKET = "OMN-27818"
SILENCE = {"silence_seconds": 43200, "look_back_seconds": 604800, "cap": 5}
LEDGER_NAME = sorted(GOVERNED_LEDGER_NAMES)[0]


def _status(lane: str, ago: timedelta) -> str:
    return f"{stamp(SWEEP_AT - ago)} | STATUS | lane={lane} | ticket={TICKET} | still working"


def _terminal(lane: str, ago: timedelta, closes: str = "") -> str:
    closing = f" | closes-CLAIM={closes}" if closes else ""
    return (
        f"{stamp(SWEEP_AT - ago)} | TERMINAL | lane={lane} | ticket={TICKET}"
        f" | outcome=done{closing} | worktree=none | delegated=0 delegation_reason=not-attempted:unknown"
    )


def _sweep(
    lines: list[str], settings: dict[str, Any] | None, *, write: bool = True
) -> tuple[HandlerLaneResultSweep, InMemoryLedger, ModelLaneResultSweepResult]:
    ledger = InMemoryLedger(lines)
    changes = {} if settings is None else {"silence_close": settings}
    handler = HandlerLaneResultSweep(
        overlay=overlay(**changes),
        ledger=ledger,
        appender=ledger,
        clock=lambda: SWEEP_AT,
        run_receipts=NoLaneRunReceipts(),
    )
    return handler, ledger, _run(handler, "c1", write)


def _run(
    handler: HandlerLaneResultSweep, correlation: str, write: bool = True
) -> ModelLaneResultSweepResult:
    return handler.handle(
        ModelLaneResultSweepCommand(
            correlation_id=correlation, since=SWEEP_AT - 6 * HOUR, write=write
        )
    )


def _closing(ledger: InMemoryLedger) -> list[str]:
    return [line for line in ledger.lines if "closed-by=lane-result-sweep" in line]


def test_silence_close_once() -> None:
    silent_at = 13 * HOUR
    lines = [
        claim("claim-only-lane", SWEEP_AT - silent_at, TICKET),
        claim("worked-then-died-lane", SWEEP_AT - 20 * HOUR, TICKET),
        _status("worked-then-died-lane", silent_at),
    ]
    handler, ledger, first = _sweep(lines, SILENCE)
    rows = _closing(ledger)
    assert len(rows) == 2
    died = next(r for r in rows if "lane=worked-then-died-lane" in r)
    assert f"closes-CLAIM={stamp(SWEEP_AT - 20 * HOUR)}" in died
    only = next(r for r in rows if "lane=claim-only-lane" in r)
    assert " | TERMINAL | " in only
    for needle in (
        f"ticket={TICKET}",
        "actor=node:node_lane_result_sweep_effect",
        "outcome=abandoned",
        f"closes-CLAIM={stamp(SWEEP_AT - silent_at)}",
        "closed-by=lane-result-sweep",
        "delegated=0 delegation_reason=not-attempted:unknown",
    ):
        assert needle in only
    assert set(first.silence_closed) == {"claim-only-lane", "worked-then-died-lane"}
    assert first.silence_remaining == 0
    assert refusal_for_payload(only + "\n", LEDGER_NAME) is None
    second = _run(handler, "c2")
    assert len(_closing(ledger)) == 2
    assert second.silence_closed == ()
    assert second.silence_remaining == 0


def test_silence_close_skips_answered_and_live() -> None:
    lines = [
        claim("answered-lane", SWEEP_AT - 20 * HOUR, TICKET),
        _terminal("answered-lane", 15 * HOUR),
        claim("live-lane", SWEEP_AT - 20 * HOUR, TICKET),
        _status("live-lane", HOUR),
        # Mirrored late: the TERMINAL names the CLAIM by stamp and sits earlier than that stamp.
        claim("late-mirror-lane", SWEEP_AT - 14 * HOUR, TICKET),
        _terminal("late-mirror-lane", 15 * HOUR, closes=stamp(SWEEP_AT - 14 * HOUR)),
        # Two lanes share one CLAIM stamp: the other lane's TERMINAL answers nothing here.
        claim("shared-stamp-a", SWEEP_AT - 20 * HOUR, TICKET),
        claim("shared-stamp-b", SWEEP_AT - 20 * HOUR, TICKET),
        _terminal("shared-stamp-b", 15 * HOUR),
    ]
    _, ledger, result = _sweep(lines, SILENCE)
    rows = _closing(ledger)
    assert [r for r in rows if "lane=answered-lane" in r] == []
    assert [r for r in rows if "lane=live-lane" in r] == []
    assert [r for r in rows if "lane=late-mirror-lane" in r] == []
    assert [r for r in rows if "lane=shared-stamp-b" in r] == []
    assert len([r for r in rows if "lane=shared-stamp-a" in r]) == 1
    assert result.silence_closed == ("shared-stamp-a",)


def test_silence_close_limits_from_overlay() -> None:
    two_hours = [claim("short-lane", SWEEP_AT - 2 * HOUR, TICKET)]
    _, long_limit, _ = _sweep(list(two_hours), SILENCE)
    assert _closing(long_limit) == []
    _, short_limit, _ = _sweep(list(two_hours), {**SILENCE, "silence_seconds": 3600})
    assert len(_closing(short_limit)) == 1

    three = [claim(f"cap-lane-{n}", SWEEP_AT - 20 * HOUR, TICKET) for n in range(3)]
    handler, capped, first = _sweep(list(three), {**SILENCE, "cap": 1})
    assert len(_closing(capped)) == 1
    assert first.silence_remaining == 2
    _run(handler, "c2")
    assert len(_closing(capped)) == 2

    old = [claim("old-lane", SWEEP_AT - timedelta(days=10), TICKET)]
    _, outside, _ = _sweep(old, {**SILENCE, "look_back_seconds": 86400})
    assert _closing(outside) == []

    _, off, result = _sweep([claim("no-setting", SWEEP_AT - 20 * HOUR, TICKET)], None)
    assert _closing(off) == []
    assert result.silence_closed == ()

    contract = load_contract(Path(node_package.__file__).parent / "contract.yaml")
    for text in (inspect.getsource(handler_module), str(contract)):
        assert "43200" not in text
        assert "604800" not in text

    # The grammar takes a second TERMINAL for one CLAIM: the sweep's own check keeps it to one.
    row = _closing(short_limit)[0]
    ledger_text = "\n".join(short_limit.lines) + "\n"
    again = row.replace(stamp(SWEEP_AT), stamp(SWEEP_AT + HOUR))
    assert refusal_for_state(again + "\n", ledger_text, LEDGER_NAME) is None
    assert refusal_for_payload(again + "\n", LEDGER_NAME) is None
