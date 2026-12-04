# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models and picker faults from the second verification pass (OMN-26620).

Failure modes:
  V1  Models opens from the setup read at start and still numbers a model 1 and
      calls it Ready after its test failed since (AC73, AC97).
  V2  with only a failed model, no blank row before Skipped (AC79).
  V3  at 80x24 a model id touches its context: claude-sonnet-4-6200k (AC85).
  V4  at 80x24 the last cell of the status is behind a sideways scroll (AC85).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelPickScreen,
    ModelTuiSelection,
    OnexTui,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_lines,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _status,
    _type,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_picker_omn26620 import (
    _picker,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = [(120, 40), (80, 24)]
_QWEN = "Qwen3.8-27B"
_BASE = "http://192.0.2.10:8000"


def _rows(status: str) -> str:
    """`models list --json` for one local model whose last test is ``status``."""
    test = {
        "provider": "local",
        "status": status,
        "tested_at": "2026-12-04T10:00:00+00:00",
        "backend_id": "local-url",
        "model": _QWEN,
        "endpoint": f"{_BASE}/v1/chat/completions",
        "reason": None if status == "passed" else "no answer",
    }
    return json.dumps(
        {
            "provider": "local",
            "set_up": True,
            "models": [_QWEN],
            "tried_first": status == "passed",
            "first_model": _QWEN if status == "passed" else None,
            "first_url": _BASE if status == "passed" else None,
            "last_test": test,
            "local_models": [
                {
                    "model": _QWEN,
                    "base_url": _BASE,
                    "backend_id": "local-url",
                    "last_test": test,
                }
            ],
        }
    )


@pytest.mark.parametrize("size", _SIZES)
async def test_models_shows_a_test_that_failed_since_the_start_read(
    size: tuple[int, int],
) -> None:
    """V1."""
    said = {
        ("models", "list"): _rows("passed"),
        ("models", "connections"): json.dumps({"connections": [], "tests": []}),
    }
    runner = _Runner([], by_command=said)
    made = OnexTui(
        root=_root, runner=runner, load_status=_status, read_server=lambda *_: {}
    )
    async with made.run_test(size=size) as pilot:
        await settle(pilot, 20)  # home has read the setup
        said[("models", "list")] = _rows("failed")
        await _type(pilot, "/model")
        await pilot.press("enter")
        await settle(pilot, 30)
        assert isinstance(made.screen, ModelPickScreen)
        shown = screen_text(made)
        assert "SKIPPED: NOT WORKING" in shown, shown
        assert "1  Qwen" not in shown, shown
        assert "● Ready" not in shown, shown


@pytest.mark.parametrize("size", _SIZES)
async def test_a_blank_row_stands_before_skipped_with_nothing_above(
    size: tuple[int, int],
) -> None:
    """V2."""
    only = model_entry(_QWEN, provider="local", url=_BASE, status="failed")
    made = app(Backend(), chosen=lambda: ModelTuiSelection(entries=(only,)))
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 10)
        lines = screen_lines(made)
        at = next(i for i, line in enumerate(lines) if "SKIPPED" in line)
        above = lines[at - 1].split("│")[1]  # the Order panel's own cells
        assert not above.strip(), "\n".join(lines)


async def test_a_model_id_never_touches_its_context() -> None:
    """V3: the 17 cell id that filled its column."""
    async with _picker((80, 24), existing=False) as (pilot, made, table, _):
        names = ("claude-haiku-4-5", "claude-sonnet-4-6")
        table.set_entries(
            [
                entry.model_copy(update={"model_id": name, "context_tokens": 200_000})
                for entry, name in zip(table.entries, names, strict=True)
            ]
        )
        await settle(pilot, 5)
        shown = screen_text(made)
        for name in names:
            line = next(line for line in shown.splitlines() if name in line)
            assert f"{name} " in line, shown
            assert "200k" in line, shown


async def test_the_status_needs_no_sideways_scroll() -> None:
    """V4: a failed saved model and enough rows for the scroll bar."""
    async with _picker((80, 24), extra_models=20) as (pilot, made, table, _):
        table.set_entries(
            [
                entry.model_copy(update={"status": "failed"})
                if f"{entry.provider}\t{entry.model_id}" in table.saved
                else entry
                for entry in table.entries
            ]
        )
        await settle(pilot, 10)
        rows = table.query_one("#mt-rows")
        assert rows.show_vertical_scrollbar
        assert rows.virtual_size.width <= rows.scrollable_content_region.width
        shown = screen_text(made)
        assert "working: test" in shown, shown
