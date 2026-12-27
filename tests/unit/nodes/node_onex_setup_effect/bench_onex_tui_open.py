# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Lab benchmark (not a test; pytest does not collect it): seconds from Enter
until each onex TUI tab shows and holds its data, once start-up has finished.

    uv run python -m tests.unit.nodes.node_onex_setup_effect.bench_onex_tui_open

The unit test beside it asserts the order of events; this prints the wall clock,
which depends on the machine and so is a reading, not a pass or fail.
"""

from __future__ import annotations

import asyncio
import tempfile
import time

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _index, _root, _type
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_timing_omn26611 import (
    _TABS,
    _Counting,
)
from tests.unit.nodes.node_onex_setup_effect.tui_parts import in_every_part


async def open_after_start_up(name: str) -> tuple[float, float]:
    """Seconds from Enter until the tab shows, and until it holds its data."""
    runner = _Counting()
    app = cli_tui.OnexTui(root=_root, runner=runner)
    async with app.run_test(size=(140, 45)) as pilot:
        begun = time.monotonic()
        await pilot.pause(0.2)
        while runner.active:
            assert time.monotonic() - begun < 60, "start-up reads never finished"
            await pilot.pause(0.05)
        await _type(pilot, f"/{name}")
        start = time.monotonic()
        await pilot.press("enter")
        shown = 0.0
        while time.monotonic() - start < 30:
            await pilot.pause(0.02)
            now = time.monotonic() - start
            if not shown and isinstance(app.screen, cli_tui._TabbedScreen):
                shown = now
            if shown and runner.active == 0:
                return shown, now
        return shown, 30.0


def main() -> None:
    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as home:
        patch.setenv("HOME", home)
        replace = in_every_part(patch.setattr)
        replace(cli_tui, "_default_index", _index)
        replace(cli_tui, "_default_read_server", lambda _base, _models: {})
        for name in _TABS:
            shown, settled = asyncio.run(open_after_start_up(name))
            print(f"/{name:<10} shown {shown:5.2f}s  settled {settled:5.2f}s")


if __name__ == "__main__":
    main()
