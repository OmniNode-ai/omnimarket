# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded seconds replayed, and the two switch-back controls of the decision (OMN-28708).

``data/own_bus_recorded_seconds.json`` holds 75 seconds of capacity notices heard on two buses at once, with the
host names and bus names replaced. A notice that bus one heard and bus two heard too, for the same host and time,
was sent by the service of bus two and is marked so here; every other one is marked as bus one's.

The switch-back tests replace the decision's ``handle`` with one that uses every notice. They show that the other
tests depend on the decision: with it replaced, the recorded host reads full again and a foreign token is sent.
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.lab_work.bus import LabWorkCaller, load_lab_work_topics
from tests.unit.lab_work.own_bus_pool import (
    OTHER,
    OWN,
    LaneBus,
    OwnBusPool,
    notice,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

MODULE = "omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_notice_uses"
RECORD = Path(__file__).parent / "data" / "own_bus_recorded_seconds.json"


def _recorded(host: str) -> list[dict[str, Any]]:
    """What bus one heard of ``host``, oldest first, each notice marked with the service that sent it."""
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    of_two = {(row[0], row[1]) for row in record["bus_two"]}
    return [
        {
            "host_name": name,
            "cores": 32,
            "load1": 0.0,
            "mem_available_bytes": 32 * 1024**3,
            "tools": [
                "git",
                "uv",
                f"bus-lane:{OTHER if (name, at) in of_two else OWN}",
            ],
            "running_units": running,
            "max_units": max_units,
            "advertised_at": f"2026-12-30T{at}+00:00",
            "cadence_seconds": record["cadence_seconds"],
        }
        for name, at, running, max_units in sorted(
            record["bus_one"], key=lambda r: r[1]
        )
        if name == host
    ]


async def _replay(lane: str) -> list[tuple[set[str], str]]:
    """After each recorded notice, at its own time: the lane words the caller holds, and the placed host."""
    bus = LaneBus(lane)
    await bus.start()
    clock = [datetime(2026, 12, 30, tzinfo=UTC)]
    caller = LabWorkCaller(bus, now=lambda: clock[0])
    await caller.start()
    seen: list[tuple[set[str], str]] = []
    try:
        for body in _recorded("host-a"):
            clock[0] = datetime.fromisoformat(body["advertised_at"])
            await bus.publish(
                load_lab_work_topics().capacity, b"host-a", json.dumps(body).encode()
            )
            placement = caller.place(repo="OmniNode-ai/omnimarket")
            words = {
                word
                for ad in caller.advertisements()
                for word in ad.tools
                if word.startswith("bus-lane:")
            }
            seen.append((words, placement.host_name if placement.placed else ""))
    finally:
        await caller.stop()
        await bus.close()
    return seen


async def test_the_recorded_host_is_placed_on_at_every_observation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    OwnBusPool(monkeypatch, tmp_path)

    seen = await _replay(OWN)

    assert len(seen) == 16
    assert seen == [({f"bus-lane:{OWN}"}, "host-a")] * 16


async def test_the_caller_on_the_other_bus_sees_only_its_own_recorded_notices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    OwnBusPool(monkeypatch, tmp_path)

    seen = await _replay(OTHER)

    # The first recorded notice is bus one's: nothing of bus two is heard yet.
    assert seen[0] == (set(), "")
    assert seen[1:] == [({f"bus-lane:{OTHER}"}, "")] * 15


def _use_every_notice(
    monkeypatch: pytest.MonkeyPatch, *, may_wait: bool
) -> list[object]:
    module = importlib.import_module(MODULE)
    asked: list[object] = []

    def handle(_self: object, request: Any) -> Any:
        asked.append(request)
        return module.ModelLabNoticeUsesResult(
            notice_uses=module.ModelLabNoticeUsesAnswer(
                uses=(True,) * len(request.notices), wait_allowed=may_wait
            )
        )

    monkeypatch.setattr(module.HandlerLabNoticeUses, "handle", handle)
    return asked


async def test_switch_back_every_notice_used_reads_the_recorded_host_full_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    OwnBusPool(monkeypatch, tmp_path)
    asked = _use_every_notice(monkeypatch, may_wait=False)

    seen = await _replay(OWN)

    assert asked, "the caller never asked the decision"
    assert [host for _, host in seen].count("") == 8


def test_switch_back_every_notice_used_sends_the_foreign_token_and_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _use_every_notice(monkeypatch, may_wait=True)
    pool = OwnBusPool(monkeypatch, tmp_path)
    pool.service_token = "tok-own"
    for at in (1.0, 11.0, 21.0):
        pool.says(at, "host-a", **notice(OWN, token="tok-own"))
        pool.says(at + 0.5, "host-a", **notice(OTHER, token="tok-other"))

    outcome = pool.run(wait=100)

    assert asked, "the command never asked the decision"
    assert pool.tokens == ["tok-other"], outcome.result.output
    assert outcome.code == 70
