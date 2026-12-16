# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26611 AC3 (amendment 1, 2026-12-13): the /model table opens from the
setup as start-up read it, then refreshes in the background.

The model list changes after start-up has read it (a model the provider now
lists). Opening /model shows the table at once from the start-up read, without
the new model; with no key pressed, the tab reads the setup again in the
background and the new model appears when the provider answers.

Failure modes each test catches: the tab waits for the provider before showing
anything (the answered-before-shown check); the tab never reads again, so a model added or a
test failed since start-up never shows until the user asks (the refresh check);
a refresh check that cannot fail (the control, with the tab's refresh switched
off, keeps the old list).
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from textual.widgets import DataTable

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _app as _servers_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _rows,
)

pytestmark = pytest.mark.unit

_PROVIDER_SECONDS = 3.0
_NEW_MODEL = "fresh-model:latest"


def _rows_with_a_new_model() -> str:
    """The same setup with one more local model on the Ollama server."""
    listed = json.loads(_rows())
    listed["models"] = [*listed["models"], _NEW_MODEL]
    ollama = next(m for m in listed["local_models"] if m["model"] == "saluki:latest")
    listed["local_models"].append(
        {
            "model": _NEW_MODEL,
            "base_url": ollama["base_url"],
            "backend_id": "local-url-4",
        }
    )
    return json.dumps(listed)


class _SlowProvider(_Runner):
    """The provider's model list takes 3 seconds, as a slow hosted API does."""

    finished = 0

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "list"):
            await asyncio.sleep(_PROVIDER_SECONDS)
            self.finished += 1
        return await super().capture(argv, stdin)


def _table_text(app: cli_tui.OnexTui) -> str | None:
    """The /model table's cells as text, or None while it is not shown."""
    tables = app.screen.query("#models")
    if not tables or tables.first().loading:
        return None
    grid = tables.first().query_one(DataTable)
    if grid.row_count == 0:
        return None
    return " ".join(
        str(cell) for row in range(grid.row_count) for cell in grid.get_row_at(row)
    )


async def _scenario() -> tuple[int, str, str | None]:
    """Provider answers finished when the first table showed (1 is the start-up
    read alone: the table did not wait for the slow provider; a count of wall
    seconds would measure the runner's load instead), its text, and the text once the
    provider's second answer has had time to land (None if never shown)."""
    runner = _SlowProvider([], by_command={("models", "list"): _rows()})
    app = _servers_app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        started = time.monotonic()
        while runner.finished < 1:
            assert time.monotonic() - started < 30.0, "the start-up read never landed"
            await pilot.pause(0.05)
        # The provider now lists one more model than start-up read.
        runner._by_command[("models", "list")] = _rows_with_a_new_model()
        await pilot.pause(0.2)
        await _type(pilot, "/model")
        opened = time.monotonic()
        await pilot.press("enter")
        while (first := _table_text(app)) is None:
            assert time.monotonic() - opened < _PROVIDER_SECONDS + 5.0, "no table"
            await pilot.pause(0.05)
        answered_when_shown = runner.finished
        # No key is pressed from here: only the tab's own background read can
        # bring the new model in.
        deadline = time.monotonic() + _PROVIDER_SECONDS + 5.0
        later = _table_text(app)
        while time.monotonic() < deadline:
            later = _table_text(app)
            if later is not None and _NEW_MODEL in later:
                break
            await pilot.pause(0.1)
        return answered_when_shown, first, later


async def test_the_model_table_opens_from_start_up_and_refreshes_in_the_background() -> (
    None
):
    answered, first, later = await _scenario()
    assert answered == 1, f"table waited for the provider ({answered} answers in)"
    assert _NEW_MODEL not in first, "the first table did not come from start-up"
    assert later is not None, "the table went away"
    assert _NEW_MODEL in later, (
        "the tab never read the setup again: the new model is missing"
    )


async def test_control_without_the_tabs_refresh_the_new_model_never_shows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: with the tab's background refresh switched off, the table
    keeps the start-up list, so the refresh check above can fail."""

    def no_refresh(_self: cli_tui.OnexTui, _screen: object) -> None:
        return None

    monkeypatch.setattr(cli_tui.OnexTui, "_refresh_tab", no_refresh)
    answered, _first, later = await _scenario()
    assert answered == 1, f"table waited for the provider ({answered} answers in)"
    assert later is not None, "the table went away"
    assert _NEW_MODEL not in later, later
