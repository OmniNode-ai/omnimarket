# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The account's service in plain words, and how to sign in (AC49, AC55).

OMN-26620. These run the shipped environments file; only the sign-in server's
address and client are replaced, by the stand-in realm.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner

from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.nodes.node_onex_sign_in_effect import cli as cli_sign_in
from omnimarket.nodes.node_onex_sign_in_effect.cli import (
    login_command,
    logout_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    SHIPPED_ENVIRONMENTS_FILE,
)
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import (
    CLIENT_ID,
    EMAIL,
    ISSUER,
    FakeRealm,
)

pytestmark = pytest.mark.unit

_SERVICE = "the OmniNode development service"
# OMN-27629: the run is `onex --dev`, so the next step is dev's own sign-in.
_NEXT = "Run onex --dev login to sign in."


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    document = yaml.safe_load(SHIPPED_ENVIRONMENTS_FILE.read_text(encoding="utf-8"))
    document["environments"]["dev"].update(issuer=ISSUER, client_id=CLIENT_ID)
    environments = tmp_path / "environments.yaml"
    environments.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    # OMN-27629: these words are dev's, so the run is `onex --dev`.
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    return tmp_path


def _said(command: object, *args: str) -> str:
    return CliRunner().invoke(command, list(args)).output


def _no_bare_dev(text: str) -> None:
    """``dev`` may appear in an address, or beside what it means."""
    rest = re.sub(r"https?://\S+", "", text)
    # OMN-27629: the flag a person types to reach dev is the command, not a bare word.
    rest = rest.replace("onex --dev ", "")
    rest = rest.replace(f"dev ({_SERVICE})", "").replace(f"dev is {_SERVICE}", "")
    if f"dev is {_SERVICE}" in text:
        # The values a person types, explained on the same screen.
        rest = rest.replace("[dev|staging|prod]", "")
    assert not re.search(r"\bdev\b", rest), text


def test_signin_no_bare_dev(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    realm = FakeRealm()
    monkeypatch.setattr(cli_sign_in, "_http", realm.client)
    _opened, opener = realm.browser()
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", opener)

    signed_out = _said(settings_group)
    assert f"Environment:  dev ({_SERVICE})" in signed_out
    signed_in = _said(login_command, "--timeout", "10")
    assert f"Signed in to {_SERVICE} as {EMAIL}." in signed_in
    again = _said(login_command, "--timeout", "10")
    assert _SERVICE in again
    shown = _said(settings_group)
    left = _said(logout_command)
    assert f"Signed out of {_SERVICE} ({EMAIL})." in left
    help_text = " ".join(_said(settings_group, "--help").split())
    assert f"dev is {_SERVICE}" in help_text
    for text in (signed_out, signed_in, again, shown, left, help_text):
        _no_bare_dev(text)


def test_an_unreachable_server_is_named_in_words(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(
        cli_sign_in,
        "_http",
        lambda: httpx.Client(transport=httpx.MockTransport(refuse)),
    )
    said = _said(login_command, "--code", "--timeout", "10")
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 22): no connection now
    # names the service by its plain name, OmniNode, not the environment.
    assert "Could not reach OmniNode." in said
    _no_bare_dev(said)


def test_settings_names_login(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    realm = FakeRealm()
    monkeypatch.setattr(cli_sign_in, "_http", realm.client)
    assert _said(settings_group).rstrip().endswith(_NEXT)
    assert _said(logout_command).rstrip().endswith(_NEXT)
    assert _NEXT not in _said(settings_group, "--json")

    _opened, opener = realm.browser()
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", opener)
    _said(login_command, "--timeout", "10")
    assert _NEXT not in _said(settings_group)
