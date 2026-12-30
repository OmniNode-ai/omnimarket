# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC15 in the onex TUI: the long-lived sign-in is offered, and a sign-in that ended says why.

Screen 1 as approved on 2026-12-16 18:20Z:
  after /login finishes, "Signed in as: ..." then the setup question, Not now (default) and Yes;
  the "Already signed in" box, for a short sign-in, adds "Stay signed in";
  signed out after a break, shift+tab says the sign-in ended and how to stay signed in.

Failure modes, listed before the code:
  T1 a sign-in that stores a short sign-in finishes with no offer
  T2 the offer's default (Enter) creates a token, or Not now runs anything
  T3 Yes does not run ``onex login --create-token``, or hides its link and code
  T4 the offer is made when the stored sign-in is already long-lived
  T5 the "Already signed in" box has no "Stay signed in" for a short sign-in, or shows it for a long-lived one
  T6 shift+tab after a break gives the generic sign-in line, or a person who never signed in is told it ended
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import CLOUD_SIGN_IN_FIRST
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    SignedInScreen,
    SignInScreen,
    StaySignedInScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    EMAIL,
    LOGIN,
    _app,
    _Disk,
    _Onex,
)

pytestmark = pytest.mark.unit

TOKEN = ("login", "--create-token")
CODE = "WDJB-MJHT"
WORDS = tui_design().words


class _Stored(_Disk):
    """The stored sign-in: who, and whether it is the short kind."""

    short: bool = True
    ended: bool = False


class _OnexWithToken(_Onex):
    """``onex login --create-token`` says its link and code, then stores a long-lived sign-in."""

    def __init__(self, disk: _Stored) -> None:
        super().__init__(disk)
        self.stored = disk

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        if argv == TOKEN:
            self.calls.append(argv)
            emit(
                "To create a long-lived sign-in for Dev, open https://auth.example.test/device "
                f"on any device and enter the code {CODE}"
            )
            emit(f"Or open https://auth.example.test/device?user_code={CODE}")
            emit("Waiting for you to approve the sign-in...")
            self.stored.short = False
            self.stored.email = EMAIL
            return 0
        return await super().stream(argv, emit, stdin)


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> _Stored:
    held = _Stored()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    monkeypatch.setattr(
        cli_tui,
        "stay_signed_in_offered",
        lambda: held.email is not None and held.short,
    )
    monkeypatch.setattr(cli_tui, "sign_in_ended", lambda: held.ended)
    return held


def _rows(app: cli_tui.OnexTui, box: str) -> list[str]:
    return [
        str(o.prompt).strip() for o in app.screen.query_one(box, OptionList).options
    ]


async def _sign_in_from_the_gate(pilot: Pilot[int], app: cli_tui.OnexTui) -> None:
    await pilot.pause(0.4)
    assert isinstance(app.screen, SignInScreen)
    await choose(pilot, app, "sign-in")
    await pilot.pause(0.6)


async def test_create_token_keeps_sign_in_t1_offered_after_a_short_sign_in(
    stored: _Stored,
) -> None:
    """T1: the sign-in finishes, then the question with Not now first and highlighted."""
    app = _app(_OnexWithToken(stored))
    async with app.run_test() as pilot:
        await _sign_in_from_the_gate(pilot, app)
        assert isinstance(app.screen, StaySignedInScreen)
        said = str(app.screen.query_one("#stay-said").render())
        assert WORDS["signed_in_as"].format(account=EMAIL) in said
        assert WORDS["stay_question"] in said
        assert _rows(app, "#stay-choices") == [WORDS["stay_not_now"], WORDS["stay_yes"]]
        choices = app.screen.query_one("#stay-choices", OptionList)
        assert choices.highlighted == 0
        # The look of the box, the same for each question that is asked this way.
        box = choices.parent
        assert isinstance(box, Widget)
        assert box.styles.border.top[0] == "round"
        assert box.region.x == 1
        assert app.screen.size.height - box.region.bottom == 1  # at the bottom
        assert box.region.width == app.screen.size.width - 2
        assert not choices.styles.border
        assert choices.region.height == 2


async def test_create_token_keeps_sign_in_t2_enter_is_not_now(stored: _Stored) -> None:
    """T2: Enter takes Not now; nothing else runs and onex is open."""
    onex = _OnexWithToken(stored)
    app = _app(onex)
    async with app.run_test() as pilot:
        await _sign_in_from_the_gate(pilot, app)
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert onex.calls == [LOGIN]
        assert not isinstance(app.screen, (StaySignedInScreen, SignInScreen))
        assert not app.gated()


async def test_create_token_keeps_sign_in_t3_yes_creates_the_token(
    stored: _Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T3: Yes runs onex login --create-token, shows its code, and asks nothing again."""
    onex = _OnexWithToken(stored)
    app = _app(onex)
    async with app.run_test() as pilot:
        await _sign_in_from_the_gate(pilot, app)
        seen: list[str] = []
        original = SignInScreen.say

        def spy(screen: SignInScreen, text: str) -> None:
            seen.append(text)
            original(screen, text)

        monkeypatch.setattr(SignInScreen, "say", spy)
        await pilot.press("down", "enter")
        await pilot.pause(0.8)
        assert onex.calls == [LOGIN, TOKEN]
        assert any(CODE in text for text in seen), seen
        assert stored.short is False
        assert not isinstance(app.screen, (StaySignedInScreen, SignInScreen))


async def test_create_token_keeps_sign_in_t4_no_offer_when_long_lived(
    stored: _Stored,
) -> None:
    """T4: a sign-in that is already long-lived is not asked about."""
    stored.short = False
    onex = _OnexWithToken(stored)
    app = _app(onex)
    async with app.run_test() as pilot:
        await _sign_in_from_the_gate(pilot, app)
        assert not isinstance(app.screen, StaySignedInScreen)
        assert onex.calls == [LOGIN]


async def test_create_token_keeps_sign_in_t5_the_signed_in_box_offers_it(
    stored: _Stored,
) -> None:
    """T5: /login with a short sign-in offers Stay signed in, which makes the same offer; Yes creates the token."""
    stored.email = EMAIL
    onex = _OnexWithToken(stored)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignedInScreen)
        assert _rows(app, "#si-choices") == [
            WORDS["signed_in_again"],
            WORDS["signed_in_stay"],
            WORDS["gate_close"],
        ]
        await pilot.press("down", "enter")
        await pilot.pause(0.4)
        assert isinstance(app.screen, StaySignedInScreen)
        assert onex.calls == []
        await pilot.press("down", "enter")
        await pilot.pause(0.8)
        assert onex.calls == [TOKEN]
        assert stored.short is False


async def test_create_token_keeps_sign_in_t5_control_long_lived_box_unchanged(
    stored: _Stored,
) -> None:
    """Control for T5: with a long-lived sign-in the box is as it was."""
    stored.email = EMAIL
    stored.short = False
    app = _app(_OnexWithToken(stored))
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        assert _rows(app, "#si-choices") == [
            WORDS["signed_in_again"],
            WORDS["gate_close"],
        ]


@pytest.mark.parametrize(
    ("ended", "key"), [(True, "cloud_sign_in_ended"), (False, CLOUD_SIGN_IN_FIRST)]
)
async def test_create_token_keeps_sign_in_t6_shift_tab_says_why(
    stored: _Stored, monkeypatch: pytest.MonkeyPatch, ended: bool, key: str
) -> None:
    """T6: signed out after a break, cloud says the sign-in ended; never signed in, the old line (control)."""
    stored.email = EMAIL
    stored.ended = ended
    monkeypatch.setattr(cli_tui, "cloud_blocker", lambda: CLOUD_SIGN_IN_FIRST)
    app = _app(_OnexWithToken(stored))
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        assert app._cloud_blocked() == WORDS[key].format(where=app._cloud_where())
