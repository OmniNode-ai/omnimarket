# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models and picker faults from the second verification pass (OMN-26620).

Failure modes:
  V1  Models opens from the setup read at start and still numbers a model 1 and
      calls it Ready after its test failed since (AC73, AC97).
  V2  with only a failed model, no blank row before Skipped (AC79).
  V3  at 80x24 a model id touches its context: claude-sonnet-4-6200k (AC85).
  V4  at 80x24 the last cell of the status is behind a sideways scroll (AC85).
  V5  a failure saved while Models is open leaves the failed model 1st (AC73,
      AC97).
  V6  an open Models page with unchanged test records keeps reading the setup.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from omnimarket.inference import local_byok_credential_adapter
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
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 36): below 30 rows
        # on a narrow window the Order panel keeps no blank rows; the column
        # names stand right above the heading.
        if size[1] < 30:
            assert "Model" in above, "\n".join(lines)
        else:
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
        lines = shown.splitlines()
        for name in names:
            at = next(i for i, line in enumerate(lines) if name in line)
            assert f"{name} " in lines[at], shown
            # Amended 2026-12-06 (OMN-26620 Amendment 22, AC110): full ids, never cut.
            # The id is the dim line under the provider's name; the context is
            # on the name's line, and still never touches the id.
            assert "200k" in lines[at - 1], shown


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
        # Amended 2026-12-05 (operator approved fix 2): the status is one line,
        # "● Not working"; the reason is in the model's details.
        assert "● Not working" in shown, shown


@pytest.fixture
def records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The saved test records, where this test can write them from outside."""
    db = tmp_path / "delegation.sqlite"
    monkeypatch.setattr(
        local_byok_credential_adapter, "default_evidence_db_path", lambda: db
    )
    path = tmp_path / "model_tests.json"
    path.write_text("{}", encoding="utf-8")
    return path


async def _open_models(made: OnexTui, pilot: object) -> None:
    await settle(pilot, 20)
    await _type(pilot, "/model")
    await pilot.press("enter")
    await settle(pilot, 30)
    assert isinstance(made.screen, ModelPickScreen)


def _listing(status: str) -> dict[tuple[str, ...], str]:
    return {
        ("models", "list"): _rows(status),
        ("models", "connections"): json.dumps({"connections": [], "tests": []}),
    }


@pytest.mark.parametrize("size", _SIZES)
async def test_a_failure_saved_while_models_is_open_is_shown(
    size: tuple[int, int], records: Path
) -> None:
    """V5: no key is pressed after the record changes."""
    said = _listing("passed")
    made = OnexTui(
        root=_root,
        runner=_Runner([], by_command=said),
        load_status=_status,
        read_server=lambda *_: {},
    )
    async with made.run_test(size=size) as pilot:
        await _open_models(made, pilot)
        assert "SKIPPED" not in screen_text(made), screen_text(made)
        said[("models", "list")] = _rows("failed")
        records.write_text(json.dumps({"local:local-url": {}}), encoding="utf-8")
        for _ in range(50):  # five seconds at most
            await asyncio.sleep(0.1)
            await pilot.pause()
            if "SKIPPED: NOT WORKING" in screen_text(made):
                break
        shown = screen_text(made)
        assert "SKIPPED: NOT WORKING" in shown, shown
        assert "1  Qwen" not in shown, shown
        assert "● Ready" not in shown, shown


async def test_unchanged_records_are_not_read_again(records: Path) -> None:
    """V6."""
    runner = _Runner([], by_command=_listing("passed"))
    made = OnexTui(
        root=_root, runner=runner, load_status=_status, read_server=lambda *_: {}
    )
    async with made.run_test(size=(120, 40)) as pilot:
        await _open_models(made, pilot)
        before = runner.calls.count(("models", "list", "--json"))
        await asyncio.sleep(4.5)  # two looks at the file
        await settle(pilot, 10)
        assert runner.calls.count(("models", "list", "--json")) == before
