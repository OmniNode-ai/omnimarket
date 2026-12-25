# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f8: the first run, read by reviewer g6.

Failure modes this catches:
- item 1: a failed task says "(ctrl+k)" on a screen where ctrl+k does nothing.
- item 2: the Setup Guide shows only at 100x34; at 80x24 the home is 15 empty
  rows with no guide, so a new person is never told where to start.
- item 3: a token-step server error and a timeout fall back to "did not finish";
  /login outside the sign-in screen never names a cause.
- item 5, 6, 7: the service has two names; "Press t on Models" and "Reopen
  Providers" name no command; a TUI-only word "TUI command" for a CLI command.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import _say, _sign_in_cause
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    one,
    screen_text,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_a23_lane4_first_run_omn26620 import (
    _first_run,
)
from tests.unit.nodes.node_onex_setup_effect.test_a23_lane4_sign_in_omn26620 import (
    _choose_sign_in,
    _failing,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    EMAIL,
    _app,
    _Disk,
    _said,
    disk,
)

__all__ = ["disk"]

pytestmark = pytest.mark.unit


def test_item1_the_fix_key_names_a_command_that_works_on_the_home_screen() -> None:
    said = _say("task_fix_key")
    assert "ctrl+k" not in said, said
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    assert said == "Change it on Providers (/config), then run the task again."


def test_item5_one_name_for_the_service_in_the_onex_tui_words() -> None:
    for key in ("gate_failed_offline", "gate_failed_server"):
        # Amended 2026-12-24 (OMN-26620 AC216): the sentence names the choice that stands there.
        said = _say(key, choice="With OmniNode")
        assert "omninode.ai" not in said, said
        assert "OmniNode" in said, said
    offline = _say("gate_failed_offline", choice="With OmniNode")
    assert offline.startswith("Could not reach OmniNode.")


def test_item6_each_word_names_the_command_that_does_it() -> None:
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    assert "Press t on Models (/model)" in _say("task_no_answer", model="m")
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    assert "Press t on Models (/model)" in _say("task_fix_test")
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    assert "Reopen Providers (/config) and try again." in _say(
        "delegation_models_unread"
    )


def test_item7_a_cli_only_command_is_called_an_onex_cli_command() -> None:
    # Amended 2026-12-06 (OMN-26620, integration: orchestrator decision 2026-12-06: a real onex CLI command typed in the TUI is sent to the terminal with its full words)
    said = _say("not_a_tui_command", command="models add openai")
    assert said == (
        "That is an onex CLI command: run onex models add openai in a terminal."
    )


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        (
            "Error: sign-in failed: the sign-in server refused the sign-in (500); "
            "nothing was stored.",
            "gate_failed_server",
        ),
        (
            "Error: sign-in failed: timed out after 300 seconds waiting for the "
            "browser sign-in; nothing was stored.",
            "gate_failed_timeout",
        ),
        (
            "Error: OmniNode could not sign you in just now. Wait a minute, then "
            "run onex login again.",
            "gate_failed_server",
        ),
        (
            "Error: The sign-in took too long. Run onex login to try again.",
            "gate_failed_timeout",
        ),
        (
            "Error: The sign-in was cancelled. Nothing was stored. Run onex login "
            "to try again.",
            "gate_failed_cancelled",
        ),
    ],
)
def test_item3_a_token_error_and_a_timeout_each_name_their_cause(
    raw: str, key: str
) -> None:
    assert _sign_in_cause(raw) == key


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        (
            "Error: sign-in failed: the sign-in server refused the sign-in (500); "
            "nothing was stored.",
            "could not sign you in just now",
        ),
        (
            "Error: sign-in failed: timed out after 300 seconds waiting for the "
            "browser sign-in; nothing was stored.",
            "took too long",
        ),
    ],
)
async def test_item3_the_sign_in_screen_says_the_cause_not_did_not_finish(
    disk: _Disk,
    raw: str,
    says: str,
) -> None:
    app = _app(_failing(disk, raw))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        await _choose_sign_in(pilot, app)
        said = _said(app)
        assert says in said, said
        assert "did not finish" not in said, said


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        (
            "Error: OmniNode could not sign you in just now. Wait a minute, then "
            "run onex login again.",
            "OmniNode could not sign you in just now",
        ),
        (
            "Error: The sign-in was cancelled. Nothing was stored. Run onex login "
            "to try again.",
            "The sign-in was cancelled.",
        ),
        (
            "Error: Could not reach OmniNode. Check your connection, then run "
            "onex login again.",
            "Could not reach OmniNode.",
        ),
    ],
)
async def test_item3_login_outside_the_sign_in_screen_says_its_cause(
    disk: _Disk,
    raw: str,
    says: str,
) -> None:
    disk.email = EMAIL
    app = _app(_failing(disk, raw))
    async with app.run_test(size=(120, 34)) as pilot:
        await pilot.pause(0.4)
        await app._run_sign_in("login")
        await pilot.pause(0.3)
        shown = screen_text(app)
        assert says in shown, shown
        assert "did not finish" not in shown, shown
        assert "/login" in shown, shown


GUIDE_SIZES = ((80, 24), (120, 33), (120, 34), (200, 50))


@pytest.mark.parametrize("size", GUIDE_SIZES)
async def test_item2_the_setup_guide_shows_wherever_it_fits(
    size: tuple[int, int],
) -> None:
    the_app = _first_run(0, "off")
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        shown = screen_text(the_app)
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the cards say Add provider, Choose models and Use Claude Code.
        for words in (
            "Add provider",
            "Choose models",
            "/model",
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
            "/config",
            "Turn on delegation",
            "/delegation",
            "Use Claude Code",
            "code as usual",
        ):
            assert words in shown, f"{size}\n{shown}"
        assert one(the_app, "#prompt").region.bottom <= size[1]


async def test_item2_a_task_sent_gives_the_room_back_to_the_conversation() -> None:
    the_app = _first_run(2, "hook")
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        # Amended 2026-12-06 (OMN-26620, operator design 2026-12-06: welcome cards and tab icons): the last card says Use Claude Code.
        assert "Use Claude Code" in screen_text(the_app)
        the_app._finish_welcome()
        await sup.settle(pilot, 2)
        assert "Use Claude Code" not in screen_text(the_app)
