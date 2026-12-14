# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26044 (operator ruling 2026-12-13T23:49:43Z): ``onex login`` succeeds for any valid credential.

A person with an API key (stdin or environment), a stored sign-in token, a stored API key, or who chooses an
interactive OAuth sign-in, always gets a working ``onex login``; it never says "Sign in first". With no
credential it says the one command that gets one. ``onex login --create-token`` makes a long-lived, refreshable
(offline) token through the device grant, so later commands are seamless with no local browser; ``onex setup``
offers it as a yes or no question that defaults to no when stdin is not a terminal.

The realm is the fake in ``fake_sign_in_realm``. The scope that asks for the long-lived token is a contract
setting (``long_lived_token_scope``), never a literal.
"""

from __future__ import annotations

from pathlib import Path

import click
import pytest
import yaml
from click.testing import CliRunner
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)

from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers import api_key_sign_in
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import (
    CLIENT_ID,
    EMAIL,
    ISSUER,
    FakeRealm,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in"
NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_sign_in_effect"
)
KEY_VAR = "ONEX_API_KEY"
SECRET = "fixture-key-0123456789"
TENANT = "fixture-tenant"
SIGN_IN_FIRST = "Sign in first"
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


@pytest.fixture
def browser_sign_in_world() -> None:
    """Override the directory's autouse fixture: this module tests the world where the flag is false."""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    environments = tmp_path / "environments.yaml"
    environments.write_text(ENVIRONMENTS)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.delenv(KEY_VAR, raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(f"{HANDLER}.time.sleep", lambda _seconds: None)
    return tmp_path


@pytest.fixture
def realm(home: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRealm:
    fake = FakeRealm(device_answers=["ok"])
    monkeypatch.setattr(sign_in_cli, "_http", fake.client)
    return fake


@pytest.fixture
def no_browser_ever(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []

    def refuse(url: str, *_args: object, **_kwargs: object) -> bool:
        opened.append(url)
        return False

    monkeypatch.setattr(sign_in_cli.webbrowser, "open", refuse)
    return opened


@pytest.fixture
def gateway_names_the_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", lambda _b, _k: TENANT)


def _terminal(monkeypatch: pytest.MonkeyPatch, *, is_terminal: bool) -> None:
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: is_terminal)


def _store(home: Path) -> StoreSignInSession:
    return StoreSignInSession(onex_home=home / ".onex")


def _login(*args: str, input: str | None = None) -> click.testing.Result:
    return CliRunner().invoke(sign_in_cli.login_command, list(args), input=input)


# --- 1. any valid credential signs in ----------------------------------------


@pytest.mark.usefixtures("gateway_names_the_tenant")
def test_an_api_key_on_stdin_signs_in_with_no_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_browser_ever: list[str]
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    result = _login("--api-key-stdin", input=SECRET + "\n")
    assert result.exit_code == 0, result.output
    assert SIGN_IN_FIRST not in result.output
    assert SECRET not in result.output
    stored = StoreGatewayCredential(onex_home=home / ".onex").load_read_credential()
    assert isinstance(stored, ModelGatewayApiKeyCredential)
    assert stored.tenant_slug == TENANT


@pytest.mark.usefixtures("gateway_names_the_tenant")
def test_an_api_key_in_the_environment_signs_in_with_no_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_browser_ever: list[str]
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    monkeypatch.setenv(KEY_VAR, SECRET)
    result = _login()
    assert result.exit_code == 0, result.output
    assert SIGN_IN_FIRST not in result.output
    assert f"tenant '{TENANT}'" in result.output


def test_a_stored_api_key_is_a_sign_in_so_login_succeeds(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_browser_ever: list[str]
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug=TENANT, api_key=SECRET, base_url="https://gateway.dev.test"
    )
    result = _login()
    assert result.exit_code == 0, result.output
    assert SIGN_IN_FIRST not in result.output
    assert TENANT in result.output
    assert SECRET not in result.output


def test_a_stored_sign_in_token_is_a_sign_in_so_login_succeeds_with_no_new_request(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    first = _login("--no-browser")
    assert first.exit_code == 0, first.output
    assert realm.calls["device_authorization"] == 1
    _terminal(monkeypatch, is_terminal=False)
    again = _login()
    assert again.exit_code == 0, again.output
    assert "Already signed in" in again.output
    assert SIGN_IN_FIRST not in again.output
    assert realm.calls["device_authorization"] == 1


def test_an_expired_stored_token_is_renewed_by_login_not_refused(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    realm.expires_in = 1
    _terminal(monkeypatch, is_terminal=True)
    assert _login("--no-browser").exit_code == 0
    _terminal(monkeypatch, is_terminal=False)
    again = _login()
    assert again.exit_code == 0, again.output
    assert "Already signed in" in again.output
    assert realm.calls["refresh_token"] >= 1


def test_an_interactive_oauth_sign_in_is_chosen_at_a_terminal(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    result = _login()
    assert result.exit_code == 0, result.output
    assert f"as {EMAIL}" in result.output
    assert realm.calls["device_authorization"] == 1


def test_no_credential_and_no_terminal_explains_the_one_command_and_never_says_sign_in_first(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    result = _login()
    assert result.exit_code != 0
    assert SIGN_IN_FIRST not in result.output
    assert "onex login --no-browser" in result.output
    assert "onex login --api-key-stdin" in result.output
    assert "device_authorization" not in realm.calls
    assert not (home / ".onex" / "credentials.json").exists()


def test_the_explicit_code_sign_in_still_runs_with_no_terminal(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    result = _login("--no-browser")
    assert result.exit_code == 0, result.output
    assert realm.calls["device_authorization"] == 1


# --- 2. a long-lived token, made with the device grant --------------------------


def test_create_token_uses_the_device_grant_with_the_contracts_scope_and_opens_no_browser(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    result = _login("--create-token")
    assert result.exit_code == 0, result.output
    document = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    scope = document["config"]["sign_in"]["long_lived_token_scope"]
    assert scope in realm.device_scopes[0].split()
    assert f"{ISSUER}/device" in result.output
    assert "ABCD-EFGH" in result.output
    session = _store(home).load("dev")
    assert session is not None
    assert session.long_lived is True
    assert session.refresh_token.get_secret_value() not in result.output


def test_a_long_lived_token_keeps_renewing_itself_and_stays_long_lived(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    realm.expires_in = 1
    _terminal(monkeypatch, is_terminal=False)
    assert _login("--create-token").exit_code == 0
    again = _login()
    assert again.exit_code == 0, again.output
    assert "Already signed in" in again.output
    session = _store(home).load("dev")
    assert session is not None
    assert session.long_lived is True
    assert realm.calls["refresh_token"] >= 1


def test_create_token_when_one_exists_makes_no_second_one(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    assert _login("--create-token").exit_code == 0
    second = _login("--create-token")
    assert second.exit_code == 0, second.output
    assert "already" in second.output.lower()
    assert realm.calls["device_authorization"] == 1


def test_create_token_replaces_a_short_sign_in_and_revokes_it(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    assert _login("--no-browser").exit_code == 0
    short = _store(home).load("dev")
    assert short is not None
    assert short.long_lived is False
    result = _login("--create-token")
    assert result.exit_code == 0, result.output
    made = _store(home).load("dev")
    assert made is not None
    assert made.long_lived is True
    assert made.refresh_token != short.refresh_token
    assert realm.calls["revoke"] == 1


def test_a_provider_that_refuses_the_scope_says_so_and_changes_nothing(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    realm.offline_allowed = False
    _terminal(monkeypatch, is_terminal=False)
    result = _login("--create-token")
    assert result.exit_code != 0
    assert "long-lived" in result.output
    assert "nothing was stored" in result.output.lower()
    assert not (home / ".onex" / "credentials.json").exists()


def test_the_scope_and_the_setup_offer_are_contract_settings_never_literals() -> None:
    document = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    declared = document["config"]["sign_in"]
    assert declared["long_lived_token_scope"] == "offline_access"
    assert declared["offer_long_lived_token_at_setup"] is True
    for path in NODE.rglob("*.py"):
        assert "offline_access" not in path.read_text(encoding="utf-8"), path
    assert "offline_access" not in (
        NODE.parent / "node_onex_setup_effect" / "cli.py"
    ).read_text(encoding="utf-8")


# --- 3. the install and setup path offers it, default no ----------------------


def test_the_offer_never_asks_and_says_no_when_stdin_is_not_a_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: asked.append("asked"))
    outcome = sign_in_cli.offer_long_lived_token(interactive=True)
    assert outcome == "not-asked"
    assert asked == []
    assert "device_authorization" not in realm.calls


def test_the_offer_never_asks_when_the_setup_is_not_interactive(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: asked.append("asked"))
    assert sign_in_cli.offer_long_lived_token(interactive=False) == "not-asked"
    assert asked == []


def test_the_offer_defaults_to_no_at_a_terminal(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    defaults: list[object] = []

    def confirm(_text: str, *, default: object = None, **_kw: object) -> bool:
        defaults.append(default)
        return bool(default)

    monkeypatch.setattr(click, "confirm", confirm)
    assert sign_in_cli.offer_long_lived_token(interactive=True) == "declined"
    assert defaults == [False]
    assert "device_authorization" not in realm.calls


def test_a_yes_at_a_terminal_creates_the_token(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    _terminal(monkeypatch, is_terminal=True)
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: True)
    assert sign_in_cli.offer_long_lived_token(interactive=True) == "created"
    session = _store(home).load("dev")
    assert session is not None
    assert session.long_lived is True


def test_a_refusal_of_the_token_never_fails_the_offer(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    realm.offline_allowed = False
    _terminal(monkeypatch, is_terminal=True)
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: True)
    assert sign_in_cli.offer_long_lived_token(interactive=True) == "failed"


def test_the_offer_is_skipped_when_a_long_lived_token_is_already_stored(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    _terminal(monkeypatch, is_terminal=False)
    assert _login("--create-token").exit_code == 0
    _terminal(monkeypatch, is_terminal=True)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: asked.append("asked"))
    assert sign_in_cli.offer_long_lived_token(interactive=True) == "already"
    assert asked == []


def test_the_contract_can_turn_the_offer_off(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import sign_in_settings

    document = yaml.safe_load(sign_in_settings.CONTRACT_PATH.read_text("utf-8"))
    document["config"]["sign_in"]["offer_long_lived_token_at_setup"] = False
    swapped = tmp_path / "contract_swapped.yaml"
    swapped.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(sign_in_settings, "CONTRACT_PATH", swapped)
    _terminal(monkeypatch, is_terminal=True)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: asked.append("asked"))
    assert sign_in_cli.offer_long_lived_token(interactive=True) == "not-offered"
    assert asked == []


def test_onex_setup_makes_the_offer_after_a_finished_unattended_run_and_it_asks_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, realm: FakeRealm
) -> None:
    """The unattended setup path calls the offer, and with no terminal it defaults to no."""
    _terminal(monkeypatch, is_terminal=False)
    seen: list[dict[str, object]] = []
    real_offer = sign_in_cli.offer_long_lived_token

    def offer(*, interactive: bool) -> str:
        seen.append({"interactive": interactive})
        return real_offer(interactive=interactive)

    monkeypatch.setattr(sign_in_cli, "offer_long_lived_token", offer)
    monkeypatch.setattr(setup_cli, "_setup_through_runtime", lambda *_a, **_k: None)
    monkeypatch.setattr(setup_cli, "_read_key", lambda *_a, **_k: None)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: asked.append("asked"))
    result = CliRunner().invoke(
        setup_cli.setup_command,
        [
            "--no-interactive",
            "--workspace",
            str(home),
            "--component",
            "delegation",
            "--provider",
            "local",
            "--url",
            "http://127.0.0.1:1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen == [{"interactive": False}]
    assert asked == []
    assert not (home / ".onex" / "credentials.json").exists()


def test_the_offer_is_not_made_under_json_output(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_cli, "_setup_through_runtime", lambda *_a, **_k: None)
    called: list[str] = []
    monkeypatch.setattr(
        sign_in_cli, "offer_long_lived_token", lambda **_k: called.append("offered")
    )
    setup_cli.offer_long_lived_token_after_setup(interactive=True, json_output=True)
    assert called == []
