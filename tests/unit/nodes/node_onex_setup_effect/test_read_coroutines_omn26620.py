# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read asked for twice leaves no coroutine unawaited (OMN-26620).

The usage and Dashboard reads run as "only the latest" workers: a second request
cancels the first, often before it has started.

Failure modes this suite is written against (enumerated before the code):
  C1  the cancelled read's coroutine was already made, and is never awaited.
  C2  the newer read does not run.
  C3  both reads run: the newer one no longer cancels the older.
"""

from __future__ import annotations

import asyncio
import gc
import warnings
from collections.abc import Callable
from typing import Any

import pytest

from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import usage

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.mark.parametrize("read", ["usage", "dashboard"])
async def test_a_read_asked_for_twice_runs_once_and_is_awaited(
    monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """C1, C2, C3."""
    reads: list[str] = []

    async def load_usage() -> Any:
        await asyncio.sleep(0)  # a real read waits, and can be called off there
        reads.append("usage")
        return usage()

    made = sup.app(load_usage=load_usage)
    state = made.dashboard_state

    async def dashboard_state() -> Any:
        await asyncio.sleep(0)
        reads.append("dashboard")
        return await state()

    monkeypatch.setattr(made, "dashboard_state", dashboard_state)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        async with made.run_test(size=(80, 24)) as pilot:
            await sup.settle(pilot, 4)
            screen: Any = made._build_tab("dashboard", sup.selection())
            await made.push_screen(screen)
            await sup.settle(pilot)
            ask: Callable[[], None] = (
                made.read_usage_again if read == "usage" else screen._read_state
            )
            reads.clear()
            ask()
            ask()
            await sup.settle(pilot)
        gc.collect()
    unawaited = [str(w.message) for w in seen if "never awaited" in str(w.message)]
    assert not unawaited, unawaited
    assert reads.count(read) == 1, f"one read should have run: {reads}"
