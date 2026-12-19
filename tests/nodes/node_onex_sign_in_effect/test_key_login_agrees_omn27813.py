# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27813: the API-key login, the settings reading and the cloud-mode refusals agree.

A key login stores a gateway API key and says it signed in; cloud mode needs an account sign-in
(``onex login``) that the key does not create. The three commands must say the same thing: the key covers
delegation with your key, and cloud mode still needs the account sign-in. A machine with an account
sign-in reads exactly as before.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import cloud_blocker
from omnimarket.nodes.node_onex_setup_effect.cli_delegation import delegation_group
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers import api_key_sign_in
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.unit.cli.test_cli_cloud import _factory

pytestmark = pytest.mark.unit

WALK = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "onex_key_login_staging_walk_2026_12_17.json"
    ).read_text(encoding="utf-8")
)
TENANT = WALK["tenant"]
SECRET = "onxk_fixture_key"
STAGING_GATEWAY = "https://staging.api.omninode.ai"
LOGIN_COMMAND = "onex --staging login"


@pytest.fixture
def browser_sign_in_world() -> None:
    """The key path is tested in the world where the contract lets a key sign in."""


@pytest.fixture(autouse=True)
def staging_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "staging")
    for name in (
        "ONEX_ENVIRONMENTS_FILE",
        "ONEX_API_KEY",
        "ONEX_API_BASE_URL",
        "ONEX_API_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sign_in_cli, "_stdin_is_terminal", lambda: False)
    monkeypatch.setattr(api_key_sign_in, "verify_with_gateway", lambda _b, _k: TENANT)
    return tmp_path


def _account_sign_in(home: Path) -> None:
    env = load_sign_in_environments()[1]["staging"]
    StoreSignInSession(onex_home=home / ".onex").save(
        ModelSignInSession(
            environment="staging",
            issuer=env.issuer,
            client_id=env.client_id,
            email="you@example.com",
            subject="s",
            token_endpoint=f"{env.issuer}/token",
            revocation_endpoint=f"{env.issuer}/revoke",
            access_token="a",
            refresh_token="r",
            access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )


def _key_login() -> str:
    result = CliRunner().invoke(
        sign_in_cli.login_command, ["--api-key-stdin"], input=SECRET + "\n"
    )
    assert result.exit_code == 0, result.output
    assert SECRET not in result.output
    return result.output


def _settings() -> str:
    result = CliRunner().invoke(sign_in_cli.settings_command, [])
    assert result.exit_code == 0, result.output
    return result.output


def _cloud_on() -> str:
    result = CliRunner().invoke(delegation_group, ["cloud", "on"])
    assert result.exit_code != 0, result.output
    return result.output


def _cloud_delegate() -> str:
    factory, made = _factory()
    result = CliRunner().invoke(
        cloud_group,
        ["delegate", "Summarize this.", "--task-type", "summarization"],
        obj={"transport_factory": factory},
    )
    assert result.exit_code != 0, result.output
    assert not made
    return result.output


def _says_account_sign_in_needed(text: str) -> bool:
    return "account sign-in" in text and LOGIN_COMMAND in text and "API key" in text


def test_key_login_settings_agree(staging_home: Path) -> None:
    login = _key_login()
    settings = _settings()
    assert f"tenant '{TENANT}'" in login
    # Never "Signed in" at login and then a bare "Not signed in" in settings.
    assert _says_account_sign_in_needed(login), login
    assert _says_account_sign_in_needed(settings), settings
    assert TENANT in settings
    assert (
        "Account:      Not signed in" in settings
    )  # the account reading itself is unchanged


def test_key_login_cloud_mode_words(staging_home: Path) -> None:
    _key_login()
    on = _cloud_on()
    delegate = _cloud_delegate()
    assert _says_account_sign_in_needed(on), on
    assert _says_account_sign_in_needed(delegate), delegate
    # The CLI's own refusal prefix is kept: the hook and TUI detect it by that start.
    assert "Cloud work needs you to sign in to STAGING first" in delegate


def test_account_sign_in_unchanged(staging_home: Path) -> None:
    # An account sign-in and no key: settings and cloud mode read as before.
    _account_sign_in(staging_home)
    settings = _settings()
    assert "Account:      you@example.com\n" in settings
    assert "API key" not in settings
    assert "account sign-in" not in settings
    assert cloud_blocker() == "cloud_not_set_up"
    # Both: the key login adds no account-sign-in sentence, settings gain no line.
    login = _key_login()
    assert "account sign-in" not in login
    both = _settings()
    assert both == settings
    assert cloud_blocker() is None
    assert json.loads(
        CliRunner().invoke(sign_in_cli.settings_command, ["--json"]).output
    ).keys() == {
        "signed_in",
        "account",
        "environment",
        "environment_label",
        "dashboard",
        "gateway",
        "environments",
    }


def test_recorded_staging_key_walk(staging_home: Path) -> None:
    """The 2026-12-17 staging walk: login said signed in, settings said not, cloud refused bare."""
    walk = {step["command"]: step["line"] for step in WALK["walk"]}
    recorded_login = walk["onex --staging login --api-key-stdin"]
    login = _key_login()
    assert (
        login.splitlines()[0] == recorded_login
    )  # the same first line the staging walk printed
    settings = _settings()
    assert walk["onex --staging settings"] in settings  # the account line is still true
    on = _cloud_on()
    delegate = _cloud_delegate()
    # The recorded contradiction: the three recorded refusals/readings carried no account sign-in sentence.
    for recorded in walk.values():
        assert "account sign-in" not in recorded
    for now in (login, settings, on, delegate):
        assert _says_account_sign_in_needed(now), now
    assert StoreGatewayCredential(
        onex_home=staging_home / ".onex"
    ).load_read_credential()
