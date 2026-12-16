# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC15: a sign-in made with ``onex login --create-token`` lasts; a short one ends after a break.

The main Mac's onex was signed out twice on 16 December. Its sign-in was the short kind, whose refresh token the
realm refuses after 30 minutes unused (Keycloak's SSO idle limit); the long-lived (offline) token has no idle limit.

Failure modes, listed before the code:
  K1 a long-lived sign-in left 35 minutes unused, its access token expired, is refused or deleted
  K2 a short sign-in left 35 minutes unused is kept, so later commands fail with no clear reason
  K3 a short sign-in that ended leaves no note, so the onex TUI cannot say why the person is signed out
  K4 the note outlives a new sign-in, so a signed-in person is told their sign-in ended
  K5 the onex TUI offers the long-lived token when one is stored, when nobody is signed in, or when the contract
     turns the offer off
  K6 the onex TUI's question drifts from the words ``onex setup`` asks

The realm is the fake in ``fake_sign_in_realm``, with its idle limit on and a clock the test moves.
"""

from __future__ import annotations

import functools
from datetime import UTC, datetime, timedelta
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    read_sign_in_settings,
)
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import (
    CLIENT_ID,
    EMAIL,
    ISSUER,
    FakeRealm,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in"
IDLE_LIMIT_S = 1800
ENVIRONMENTS = f"""
default_environment: dev
environments:
  dev:
    issuer: {ISSUER}
    client_id: {CLIENT_ID}
    dashboard: https://dashboard.dev.test
    dashboard_sign_in: https://dashboard.dev.test/auth/login
    gateway: https://gateway.dev.test
"""


class _Clock:
    """One clock for onex and the realm, moved forward by the test."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def wait(self, minutes: int) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def browser_sign_in_world() -> None:
    """Override the directory's autouse fixture: these tests choose the terminal themselves."""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    environments = tmp_path / "environments.yaml"
    environments.write_text(ENVIRONMENTS)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.delenv("ONEX_API_KEY", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.setattr(f"{HANDLER}.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(sign_in_cli.webbrowser, "open", lambda *_a, **_k: False)
    return tmp_path


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    moved = _Clock()
    monkeypatch.setattr(
        sign_in_cli,
        "HandlerOnexSignIn",
        functools.partial(sign_in_cli.HandlerOnexSignIn, clock=moved),
    )
    return moved


@pytest.fixture
def realm(home: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> FakeRealm:
    fake = FakeRealm(device_answers=["ok", "ok"], idle_limit_seconds=IDLE_LIMIT_S)
    fake.clock = clock
    monkeypatch.setattr(sign_in_cli, "_http", fake.client)
    return fake


def _terminal(monkeypatch: pytest.MonkeyPatch, *, is_terminal: bool) -> None:
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: is_terminal)


def _login(*args: str) -> click.testing.Result:
    return CliRunner().invoke(sign_in_cli.login_command, list(args))


def _stored(home: Path) -> object:
    return StoreSignInSession(onex_home=home / ".onex").load("dev")


def _short_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    _terminal(monkeypatch, is_terminal=True)
    made = _login("--no-browser")
    assert made.exit_code == 0, made.output


# --- K1 / K2: what 35 minutes unused does -------------------------------------------------


def test_create_token_keeps_sign_in_after_35_minutes_unused(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K1: past the idle limit and the access token's life, the long-lived sign-in renews and stays."""
    _terminal(monkeypatch, is_terminal=False)
    assert _login("--create-token").exit_code == 0
    clock.wait(35)
    _environment, session = sign_in_cli.signed_in_session()
    assert session.email == EMAIL
    assert session.long_lived is True
    assert realm.calls["refresh_token"] == 1
    assert _stored(home) is not None


def test_create_token_keeps_sign_in_where_a_short_one_ends(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K2: the same 35 minutes end a short sign-in; it is refused, deleted and says to sign in again."""
    _short_sign_in(monkeypatch)
    clock.wait(35)
    with pytest.raises(click.ClickException) as ended:
        sign_in_cli.signed_in_session()
    assert "sign in again" in ended.value.message.lower()
    assert _stored(home) is None


def test_create_token_keeps_sign_in_control_a_short_one_used_in_time_renews(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for K2: the idle rule refuses only a break; used within 30 minutes, a short one renews."""
    _short_sign_in(monkeypatch)
    clock.wait(10)
    _environment, session = sign_in_cli.signed_in_session()
    assert session.email == EMAIL
    assert realm.calls["refresh_token"] == 1


# --- K3 / K4: the note that a sign-in ended -----------------------------------------------


def test_create_token_keeps_sign_in_notes_a_short_sign_in_that_ended(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K3: a refused short sign-in leaves a note, read from disk only."""
    _short_sign_in(monkeypatch)
    assert sign_in_cli.sign_in_ended() is False
    clock.wait(35)
    with pytest.raises(click.ClickException):
        sign_in_cli.signed_in_session()
    assert sign_in_cli.sign_in_ended() is True


def test_create_token_keeps_sign_in_a_new_sign_in_clears_the_note(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K4: the next sign-in, here the long-lived one, removes the note."""
    _short_sign_in(monkeypatch)
    clock.wait(35)
    with pytest.raises(click.ClickException):
        sign_in_cli.signed_in_session()
    _terminal(monkeypatch, is_terminal=False)
    made = _login("--create-token")
    assert made.exit_code == 0, made.output
    assert sign_in_cli.sign_in_ended() is False


def test_create_token_keeps_sign_in_a_never_signed_in_home_has_no_note(
    home: Path,
) -> None:
    """Control for K3: nobody ever signed in, so nothing ended."""
    assert sign_in_cli.sign_in_ended() is False


# --- K5 / K6: when the onex TUI offers the long-lived token -------------------------------


def test_create_token_keeps_sign_in_offered_only_for_a_short_sign_in(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K5: offered for a stored short sign-in; not when signed out, and not once a long-lived one is stored."""
    assert sign_in_cli.stay_signed_in_offered() is False
    _short_sign_in(monkeypatch)
    assert sign_in_cli.stay_signed_in_offered() is True
    _terminal(monkeypatch, is_terminal=False)
    assert _login("--create-token").exit_code == 0
    assert sign_in_cli.stay_signed_in_offered() is False


def test_create_token_keeps_sign_in_offer_follows_the_contract(
    home: Path, clock: _Clock, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K5: the contract's ``offer_long_lived_token_at_setup`` turns the onex TUI's offer off too."""
    _short_sign_in(monkeypatch)
    settings = read_sign_in_settings().model_copy(
        update={"offer_long_lived_token_at_setup": False}
    )
    monkeypatch.setattr(sign_in_cli, "read_sign_in_settings", lambda: settings)
    assert sign_in_cli.stay_signed_in_offered() is False


def test_create_token_keeps_sign_in_one_question_for_setup_and_the_tui(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K6: ``onex setup`` asks the shared question word for word, and the onex TUI shows the same one."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    asked: list[str] = []

    def confirm(text: str, default: bool = False) -> bool:
        asked.append(text)
        return False

    _terminal(monkeypatch, is_terminal=True)
    monkeypatch.setattr(sign_in_cli.click, "confirm", confirm)
    store = StoreSignInSession(onex_home=home / ".onex")
    monkeypatch.setattr(sign_in_cli, "_store", lambda: store)
    monkeypatch.setattr(store, "load", lambda _environment: None)
    sign_in_cli.offer_long_lived_token(interactive=True)
    assert asked == [sign_in_cli.LONG_LIVED_OFFER]
    assert tui_design().words["stay_question"] == sign_in_cli.LONG_LIVED_OFFER
