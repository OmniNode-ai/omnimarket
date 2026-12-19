# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 Amendment 10 (YES OMN-27629, 2026-12-19): with only a saved cloud key,
``onex login`` signs the person in, so ``onex cloud delegate`` (E17) can then run.

Failures these catch, each seen on omnimarket dev 0d97373322 with onex 0.0.7:
- at a terminal, login printed "Already signed in ... with an API key" and stopped
  without signing in, so cloud delegate kept saying "sign in first" (a loop);
- with no terminal, the same line claimed a sign-in that cloud work does not accept;
- a fix that forgets the saved key, or that signs in twice.
The realm is the fake in ``fake_sign_in_realm``; only HTTP is substituted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
    stored_api_key_tenant,
)
from tests.nodes.node_onex_sign_in_effect import (
    test_login_any_credential_token_omn26044 as base,
)
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import EMAIL, FakeRealm
from tests.unit.cli.test_cli_cloud import _factory

pytestmark = pytest.mark.unit

# The OMN-26044 module's fixtures and helpers, reused rather than copied.
browser_sign_in_world = base.browser_sign_in_world
home = base.home
realm = base.realm
no_browser_ever = base.no_browser_ever
gateway_names_the_tenant = base.gateway_names_the_tenant
SECRET = base.SECRET
TENANT = base.TENANT
_login = base._login
_store = base._store
_terminal = base._terminal

GATEWAY = "https://gateway.dev.test"  # the dev gateway in the fixture environments file
ALREADY = "Already signed in"


def _saved_key(home: Path) -> None:
    StoreGatewayCredential(onex_home=home / ".onex").save_api_key(
        tenant_slug=TENANT, api_key=SECRET, base_url=GATEWAY
    )


@pytest.mark.usefixtures("gateway_names_the_tenant")
def test_a_saved_key_at_a_terminal_starts_the_sign_in(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _saved_key(home)
    _terminal(monkeypatch, is_terminal=True)
    result = _login()
    assert result.exit_code == 0, result.output
    assert ALREADY not in result.output, result.output
    assert "Your saved cloud key stays." in result.output, result.output
    assert realm.calls["device_authorization"] == 1
    assert f"as {EMAIL}" in result.output
    assert _store(home).load("dev") is not None
    # The saved key is kept, untouched.
    assert stored_api_key_tenant(home / ".onex") == TENANT
    assert SECRET not in result.output


@pytest.mark.usefixtures("gateway_names_the_tenant")
def test_after_that_sign_in_cloud_delegate_sends_the_task(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    for name in ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    _saved_key(home)
    _terminal(monkeypatch, is_terminal=True)
    assert _login().exit_code == 0
    factory, made = _factory()
    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize this.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(home / "runs"),
        ],
        obj={"transport_factory": factory},
    )
    assert result.exit_code == 0, result.output
    assert "sign in to DEV first" not in result.output
    assert len(made) == 1


def test_a_saved_key_with_no_terminal_exits_0_and_never_claims_a_sign_in(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    realm: FakeRealm,
    no_browser_ever: list[str],
) -> None:
    _saved_key(home)
    _terminal(monkeypatch, is_terminal=False)
    result = _login()
    assert result.exit_code == 0, result.output
    assert TENANT in result.output
    assert ALREADY not in result.output, result.output
    assert "--create-token" not in result.output, result.output
    assert "onex --dev login" in result.output
    assert "--api-key-file" in result.output
    assert "device_authorization" not in realm.calls
    assert SECRET not in result.output
