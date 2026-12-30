# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The TUI on a person's own computer still takes a server of the home network (OMN-28737).

The cloud refuses every server address (AC13). This is the other side, and the failure to
catch is a refusal of private numbers that reaches the person's own onex too: the window
then says that it could not read the address, or the save that follows fails.

The window's test is the real ``onex models discover``, and the save is the real ``onex
models add`` with the arguments the TUI builds. Only the last step of a connection is a
stand-in: the home address leads to a server of this test.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from click.testing import CliRunner
from textual.widgets import Input, Static

from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.nodes.node_model_setup_effect.cli_catalog import discover_command
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelTuiSetupChoice,
)
from tests.e2e.test_own_server_address_omn28737 import (
    HOME,
    KEY,
    MODEL,
    Net,
    _real_list,
    models_add,
    net,
    server,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    settle,
    start,
    until,
)

__all__ = ["net"]
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(120)]


class RealDiscover(Backend):
    """The stub runner, except that ``onex models discover`` is the real command."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("models", "discover"):
            return await super().capture(argv, stdin)
        done = await asyncio.to_thread(
            CliRunner().invoke, discover_command, list(argv[2:]), input=stdin
        )
        return done.exit_code, done.stdout, done.stderr


@pytest.mark.parametrize("provider", ["local", "openai_compatible"])
async def test_the_window_takes_an_address_of_the_home_network(
    provider: str, net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[str | None] = []
    # The suite reads a model list on loopback only. The home address is a stand-in
    # socket of ``net``, so the window's test may use the real read.
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _real_list)
    with server() as (port, seen):
        url = f"http://{HOME}:{port}"
        made = app(RealDiscover())
        async with made.run_test(size=(140, 40)) as pilot:
            await start(pilot)
            window = KeyScreen(
                provider, change=False, runner=made._runner, list_models=None
            )
            made.push_screen(window, kept.append)
            await settle(pilot)
            window.query_one("#ks-field", Input).value = url
            for box in window.query("#ks-key").results(Input):
                box.value = KEY

            def said() -> str:
                return str(window.query_one("#ks-check", Static).render())

            assert await until(pilot, lambda: "1 model" in said()), said()
            key = window.entered_key
            await pilot.click("#ks-save")
            assert await until(pilot, lambda: bool(kept))
        assert {one["right_key"] for one in seen} == {provider == "openai_compatible"}
        assert kept == [url]
        choice = ModelTuiSetupChoice(
            provider=provider, url=kept[0], models=(MODEL,), key=key
        )
        _, stored = await asyncio.to_thread(
            models_add, choice.models_argv(), url, tmp_path, monkeypatch
        )
    assert url in stored
    assert set(net.dialled) == {HOME}
