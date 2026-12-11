# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Delegation tab shows only the agent that works today, Claude Code.

Operator 2026-12-01: "other than claude all coming soon", then "remove Coming
soon (19)".

Failure modes:
  C1  an agent that comes later has a row, a switch or its name on the page.
  C2  the Coming soon row, or the mark no row carries, is still shown.
  C3  one switched on before still counts as enabled though it has no switch.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_toggle import ToggleSwitch
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    lines_of,
    text_of,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("size", sup.SIZES)
async def test_only_claude_code_is_on_the_page(size: tuple[int, int]) -> None:
    """C1, C2, C3."""
    cli_tui.AgentStore._path.parent.mkdir(parents=True, exist_ok=True)
    cli_tui.AgentStore._path.write_text(json.dumps({"kilo": True, "codex": True}))
    app = sup.app(delegation="off")
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        keys = [s.name for s in app.screen.query(ToggleSwitch)]
        legend = app.screen.query_one("#dlegend").display
        text = sup.screen_text(app)
    assert keys == ["claude_code"], keys
    assert legend is False
    # Review R8: one switch, so its state is said, not counted.
    assert "Delegation is off" in text, text
    assert "Coming soon" not in text, text
    later = [a.name for a in tui_design().delegation.agents if a.soon]
    assert len(later) == 19, later
    assert not [n for n in later if n in text and n not in ("Pi", "Amp")], text


# R1 a state with no message, or the wrong one; R2 ready and not ready are said
# together; R3 the message stays after the switch changed or a model was added
_OFF, _ON = "off", "hook"
_HAS, _LACKS = {"prompt_hook": "installed"}, {"prompt_hook": "missing"}


@pytest.mark.parametrize(
    ("delegation", "hooks", "claude", "models", "said"),
    [
        # AC76 explains what Claude does while delegation is off.
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
        (
            _OFF,
            {},
            "ready",
            True,
            "Claude Code does the work itself. Turn it on to send tasks to your models.",
        ),
        (_OFF, {}, "installed", True, "Ready to connect. Turning it on adds"),
        (
            _ON,
            _HAS,
            "ready",
            True,
            "Claude Code sends tasks to your models through the onex plugin.",
        ),
        (
            _OFF,
            {},
            "ready",
            False,
            "No model can run tasks yet. Add a provider on Providers (/config).",  # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only).
        ),
        (
            _OFF,
            {},
            "installed",
            False,
            "No model can run tasks yet. Add a provider on Providers (/config).",  # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only).
        ),
        (
            _ON,
            _HAS,
            "ready",
            False,
            "No model can run tasks yet. Add a provider on Providers (/config).",  # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only).
        ),
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): "the onex plugin".
        (_ON, _HAS, "installed", True, "Not ready. The onex plugin is missing from"),
        # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees)
        ("unknown", {}, "ready", True, "onex could not read the delegation state."),
        # AC66 gives a plain sign-in step without a terminal command.
        (
            _OFF,
            {},
            "signed_out",
            True,
            "Claude Code is not signed in. Open Claude Code and sign in, then turn this on.",
        ),
        (_OFF, {}, "not_installed", True, "Not ready. Claude Code is not installed."),
        (_OFF, {}, "unknown", True, "Not ready. Claude Code could not be reached."),
    ],
)
@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
async def test_every_state_says_ready_or_what_is_missing(
    delegation: str,
    hooks: dict[str, str],
    claude: str,
    models: bool,
    said: str,
    size: tuple[int, int],
) -> None:
    """R1, R2."""
    app = sup.app(delegation=delegation, hooks=hooks)
    async with app.run_test(size=size) as pilot:
        vars(app)["claude_code"] = _state(claude)
        await sup.settle(pilot, 4)
        chosen = sup.selection() if models else cli_tui.ModelTuiSelection()
        await app.push_screen(app._build_tab("delegation", chosen))
        await sup.settle(pilot)
        shown = _panel_words(app)
    assert said in shown, shown
    states = [
        w
        for w in (
            "Ready to connect",
            "Not ready.",
            "No model can run",
            "Claude Code is not signed in",
        )
        if w in shown
    ]
    # Ready says no more than the switch and its explanation do.
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    ready = said in (
        "Claude Code sends tasks to your models through the onex plugin.",
        "Claude Code does the work itself. Turn it on to send tasks to your models.",
        "onex could not read the delegation state.",
    )
    assert len(states) == (0 if ready else 1), states
    assert all(shown.count(state) == 1 for state in states), shown
    assert "Claude Code does every task itself." not in shown, shown
    assert "Small, clear tasks" not in shown, shown


async def test_a_missing_hook_is_not_called_connected() -> None:
    """R1: the hook's own line already says what is wrong."""
    app = sup.app(delegation=_ON, hooks=_LACKS)
    async with app.run_test(size=(140, 40)) as pilot:
        vars(app)["claude_code"] = _state("ready")
        await sup.open_tab(pilot, app, "delegation")
        assert "Small, clear tasks" not in sup.screen_text(app)
        assert "not installed" in sup.screen_text(app)


async def test_nothing_is_claimed_while_it_is_read_or_switching() -> None:
    """R1: no answer yet is neither ready nor not ready."""
    app = sup.app(delegation=_OFF)
    async with app.run_test(size=(140, 40)) as pilot:
        vars(app)["claude_code"] = _state("ready")
        await sup.open_tab(pilot, app, "delegation")
        screen = app.screen
        assert isinstance(screen, cli_tui.DelegationScreen)
        screen._switching = True
        screen._show_turn()
        await sup.settle(pilot)
        shown = sup.screen_text(app)
    assert "Ready to connect" not in shown
    assert "Not ready" not in shown


async def test_the_message_follows_the_switch() -> None:
    """R3."""
    app = sup.app(delegation=_OFF)
    async with app.run_test(size=(140, 40)) as pilot:
        vars(app)["claude_code"] = _state("ready")
        await sup.open_tab(pilot, app, "delegation")
        screen = app.screen
        assert isinstance(screen, cli_tui.DelegationScreen)
        screen.show_state("hook", dict(_HAS))
        await sup.settle(pilot)
        said = _panel_words(app)
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
        assert (
            "Claude Code sends tasks to your models through the onex plugin." in said
        ), said
        assert "Small, clear tasks" not in said, said
        screen.show_state("off", {})
        await sup.settle(pilot)
        said = _panel_words(app)
        assert (
            "Claude Code does the work itself. Turn it on to send tasks to your models."
            in said
        ), said
        assert (
            "Claude Code sends tasks to your models through the onex plugin."
            not in said
        ), said
        assert "Claude Code does every task itself." not in said, said


def _panel_words(app: cli_tui.OnexTui) -> str:
    """The words beside the switch and the note under it, as one line: they wrap
    in their column (review R8), between the switch and the other panel."""
    rows = [
        text_of(row).strip()
        for part in ("#dsays", "#dnote")
        for row in lines_of(app, app.screen.query_one(part))
    ]
    return " ".join(" ".join(rows).split())


def _state(name: str) -> Callable[[], Awaitable[tuple[str, str]]]:
    async def answer() -> tuple[str, str]:
        return name, ""

    return answer


async def test_the_message_agrees_with_the_note_when_there_is_no_model() -> None:
    """R4: Ready to connect stayed above a note asking for a model."""
    app = sup.app(delegation="off")
    async with app.run_test(size=(140, 40)) as pilot:
        vars(app)["claude_code"] = _state("ready")
        await sup.open_tab(pilot, app, "delegation")
        screen = app.screen
        assert isinstance(screen, cli_tui.DelegationScreen)
        screen._selection = cli_tui.ModelTuiSelection()
        await pilot.press("space")
        await sup.settle(pilot)
        shown = _panel_words(app)
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-05: space says what to do)
    assert "Add a model first with /config" in shown
    assert "Ready to connect" not in shown
    assert shown.count("Add a model first with /config") == 1


async def test_switching_on_does_not_call_the_plugin_it_installed_missing() -> None:
    """R5 (AC94): the first switch on installs the plugin, so Claude Code reads
    ready only afterwards. The page then said "Not ready. The ONEX plugin is
    missing" while `claude plugin list` showed it enabled (real run of
    c9008873, 2 of 2 fresh homes)."""
    from rich.text import Text

    app = sup.app(delegation=_OFF)
    installed = {"done": False}

    async def claude() -> tuple[str, str]:
        return ("ready" if installed["done"] else "installed"), ""

    async def apply(choice: object) -> Text:
        installed["done"] = True
        app.screen.show_state("hook", dict(_HAS))
        return Text("on")

    async with app.run_test(size=(140, 40)) as pilot:
        vars(app)["claude_code"] = claude
        vars(app)["apply_delegation"] = apply
        await sup.open_tab(pilot, app, "delegation")
        screen = app.screen
        assert isinstance(screen, cli_tui.DelegationScreen)
        await screen._switch(app)
        await sup.settle(pilot)
        shown = _panel_words(app)
    assert installed["done"], shown
    assert "missing from Claude Code" not in shown, shown
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert "Claude Code sends tasks to your models through the onex plugin." in shown, (
        shown
    )
    assert "Small, clear tasks" not in shown, shown
