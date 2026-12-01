# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex login``, ``onex logout`` and ``onex settings``, one test per failure mode (OMN-25070).

The failure modes were listed in the spec before any code (AC8 to AC11):
the browser cannot be opened; the loopback port is taken; the person cancels
in the browser; the callback carries a wrong state; the code flow is denied or
expires; Keycloak is unreachable; the access token expires and the refresh
works, or the refresh token is revoked; logout with the network down; a second
login while signed in; switching environment while signed in; a loose
credentials.json mode; tokens leaking into output, files or the browser
address; a machine credential from ``onex auth login`` overwritten or confused;
a token from another environment's issuer.

The realm is the fake in ``fake_sign_in_realm`` (real RS256 signatures over an
``httpx.MockTransport``). The end-to-end proof against a real Keycloak is
tests/integration/cli/test_sign_in_keycloak_e2e_omn25070.py.
"""

from __future__ import annotations

import re
import stat
import time
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
from pathlib import Path

import click
import httpx
import pytest
import yaml
from click.testing import CliRunner, Result
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.cli.cli_auth import auth_group
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect import cli as cli_sign_in
from omnimarket.nodes.node_onex_sign_in_effect.cli import (
    browser_can_open,
    login_command,
    logout_command,
    settings_command,
    signed_in_session,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    HandlerOnexSignIn,
    SignInTokenFile,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    SHIPPED_ENVIRONMENTS_FILE,
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import (
    CLIENT_ID,
    EMAIL,
    ISSUER,
    OTHER_ISSUER,
    FakeRealm,
)

pytestmark = pytest.mark.unit

ENVIRONMENTS = f"""
default_environment: dev
environments:
  dev:
    issuer: {ISSUER}
    client_id: {CLIENT_ID}
    dashboard: https://dashboard.dev.test
    dashboard_sign_in: https://dashboard.dev.test/auth/login
    gateway: https://gateway.dev.test
  staging:
    issuer: {OTHER_ISSUER}
    client_id: {CLIENT_ID}
    dashboard: https://dashboard.staging.test
    gateway: https://gateway.staging.test
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    environments = tmp_path / "environments.yaml"
    environments.write_text(ENVIRONMENTS)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    return tmp_path


@pytest.fixture
def realm(monkeypatch: pytest.MonkeyPatch) -> FakeRealm:
    fake = FakeRealm()
    monkeypatch.setattr(cli_sign_in, "_http", fake.client)
    return fake


def _browser(
    monkeypatch: pytest.MonkeyPatch, realm: FakeRealm, **kwargs: object
) -> list[str]:
    opened, opener = realm.browser(**kwargs)
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", opener)
    return opened


def _run(command: object, *args: str) -> Result:
    return CliRunner().invoke(command, list(args), catch_exceptions=False)


def _store(home: Path) -> StoreSignInSession:
    return StoreSignInSession(onex_home=home / ".onex")


def _signed_in(monkeypatch: pytest.MonkeyPatch, realm: FakeRealm, home: Path) -> None:
    _browser(monkeypatch, realm)
    result = _run(login_command, "--timeout", "10")
    assert result.exit_code == 0, result.output


def _dev() -> ModelSignInEnvironment:
    return load_sign_in_environments()[1]["dev"]


# -- the browser goes on to the dashboard ------------------------------------


def _answer(realm: FakeRealm) -> object:
    deadline = time.monotonic() + 6
    while not realm.answers and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(realm.answers) == 1, "the browser got no answer"
    return realm.answers[0]


@pytest.mark.parametrize("blocks", [False, True], ids=["normal", "blocking-opener"])
def test_a_finished_sign_in_sends_the_browser_to_the_dashboard_sign_in(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch, blocks: bool
) -> None:
    _browser(monkeypatch, realm, blocks=blocks)
    result = _run(login_command, "--timeout", "10")
    assert result.exit_code == 0, result.output
    answer = _answer(realm)
    assert answer.status_code == 303
    # Exactly the configured address: no code, state or token travels with it.
    assert answer.headers["location"] == "https://dashboard.dev.test/auth/login"
    assert answer.headers["referrer-policy"] == "no-referrer"


def test_without_a_dashboard_sign_in_the_browser_goes_to_the_dashboard(
    realm: FakeRealm,
) -> None:
    _opened, opener = realm.browser()
    with realm.client() as client:
        service = HandlerOnexSignIn(environment=_dev_from(realm), http=client)
        assert service.sign_in_with_browser(open_browser=opener, timeout_seconds=10)
    assert _answer(realm).headers["location"] == "d"


@pytest.mark.parametrize(
    "browser",
    [{"state": "forged-state"}, {"error": "access_denied"}, {"code": "refused-code"}],
    ids=["wrong-state", "cancelled", "refused-exchange"],
)
def test_a_sign_in_that_did_not_finish_never_reaches_the_dashboard(
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
    browser: dict[str, str],
) -> None:
    _browser(monkeypatch, realm, **browser)
    result = CliRunner().invoke(login_command, ["--timeout", "10"])
    assert result.exit_code != 0
    answer = _answer(realm)
    assert answer.status_code == 400
    assert "location" not in answer.headers
    assert "Return to your terminal" in answer.text
    assert not (home / ".onex" / "credentials.json").exists()


def test_the_shipped_dev_entry_sends_the_browser_to_the_dev_dashboard_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(SHIPPED_ENVIRONMENTS_FILE))
    dev = load_sign_in_environments()[1]["dev"]
    assert dev.dashboard_sign_in == f"{dev.dashboard}/auth/login"


# -- AC8: sign in -----------------------------------------------------------


def test_browser_sign_in_stores_the_tokens_at_0600_and_prints_the_account(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _browser(monkeypatch, realm)
    result = _run(login_command, "--timeout", "10")
    assert result.exit_code == 0, result.output
    assert f"Signed in to dev as {EMAIL}." in result.output
    credentials = home / ".onex" / "credentials.json"
    assert stat.S_IMODE(credentials.stat().st_mode) == 0o600
    session = _store(home).load("dev")
    assert session is not None
    assert session.email == EMAIL
    assert session.issuer == ISSUER
    # PKCE S256 and a loopback redirect on a port the system picked.
    assert "code_challenge_method=S256" in opened[0]
    assert re.search(
        r"redirect_uri=http%3A%2F%2F127\.0\.0\.1%3A\d+%2Fcallback", opened[0]
    )
    assert realm.calls.get("authorization_code") == 1


@pytest.mark.parametrize(
    ("environ", "platform", "no_browser"),
    [
        (
            {"SSH_CONNECTION": "203.0.113.1 22 203.0.113.2 22", "DISPLAY": ":0"},
            "linux",
            False,
        ),
        ({}, "linux", False),
        ({"DISPLAY": ":0"}, "linux", True),
    ],
    ids=["ssh", "linux-no-display", "no-browser-flag"],
)
def test_no_browser_is_tried_over_ssh_without_a_display_or_when_asked(
    environ: dict[str, str], platform: str, no_browser: bool
) -> None:
    assert not browser_can_open(
        no_browser=no_browser, environ=environ, platform=platform
    )


def test_control_a_desktop_tries_the_browser() -> None:
    assert browser_can_open(
        no_browser=False, environ={"DISPLAY": ":0"}, platform="linux"
    )
    assert browser_can_open(no_browser=False, environ={}, platform="darwin")


def test_an_opener_that_fails_falls_back_to_the_code_sign_in(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", lambda _url: False)
    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in.time.sleep",
        lambda _s: None,
    )
    result = _run(login_command)
    assert result.exit_code == 0, result.output
    assert "No browser could be opened; signing in with a code." in result.output
    assert "enter the code ABCD-EFGH" in result.output
    assert realm.calls.get("device_authorization") == 1
    assert _store(home).load("dev") is not None


def test_code_sign_in_with_no_browser_prints_the_code_and_finishes_on_approval(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli_sign_in.webbrowser, "open", lambda _url: pytest.fail("opened")
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in.time.sleep",
        lambda _s: None,
    )
    result = _run(login_command, "--no-browser")
    assert result.exit_code == 0, result.output
    assert f"open {ISSUER}/device and enter the code ABCD-EFGH" in result.output
    assert f"Signed in to dev as {EMAIL}." in result.output
    assert realm.calls.get("urn:ietf:params:oauth:grant-type:device_code") == 2


def test_a_taken_loopback_port_falls_back_instead_of_failing(realm: FakeRealm) -> None:
    def taken() -> object:
        raise OSError(98, "Address already in use")

    with realm.client() as client:
        service = HandlerOnexSignIn(environment=_dev_from(realm), http=client)
        assert (
            service.sign_in_with_browser(
                open_browser=lambda _url: pytest.fail("opened"),
                timeout_seconds=1,
                server_factory=taken,
            )
            is None
        )


def _dev_from(realm: FakeRealm) -> ModelSignInEnvironment:
    return ModelSignInEnvironment(
        name="dev", issuer=realm.issuer, client_id=CLIENT_ID, dashboard="d", gateway="g"
    )


def test_a_wrong_state_is_refused_and_nothing_is_stored(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _browser(monkeypatch, realm, state="forged-state")
    result = CliRunner().invoke(login_command, ["--timeout", "10"])
    assert result.exit_code != 0
    assert "the state value did not match" in result.output
    assert "Traceback" not in result.output
    assert realm.calls.get("authorization_code") is None
    assert not (home / ".onex" / "credentials.json").exists()


def test_cancelling_in_the_browser_stores_nothing_and_says_so(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _browser(monkeypatch, realm, error="access_denied")
    result = CliRunner().invoke(login_command, ["--timeout", "10"])
    assert result.exit_code != 0
    assert "cancelled in the browser" in result.output
    assert not (home / ".onex" / "credentials.json").exists()


def test_a_browser_that_never_returns_times_out_and_stores_nothing(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_sign_in.webbrowser, "open", lambda _url: True)
    result = CliRunner().invoke(login_command, ["--timeout", "1"])
    assert result.exit_code != 0
    assert "timed out after 1 seconds" in result.output
    assert not (home / ".onex" / "credentials.json").exists()


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ("access_denied", "denied on the code page"),
        ("expired_token", "the code expired"),
    ],
)
def test_a_denied_or_expired_code_stores_nothing_and_says_which(
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    said: str,
) -> None:
    realm.device_answers = ["authorization_pending", answer]
    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in.time.sleep",
        lambda _s: None,
    )
    result = CliRunner().invoke(login_command, ["--no-browser"])
    assert result.exit_code != 0
    assert said in result.output
    assert not (home / ".onex" / "credentials.json").exists()


def test_an_unreachable_keycloak_is_named_without_a_traceback(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    realm.reachable = False
    _browser(monkeypatch, realm)
    result = CliRunner().invoke(login_command, ["--timeout", "5"])
    assert result.exit_code == 1
    assert f"cannot reach the sign-in server for dev ({ISSUER})" in result.output
    assert "Traceback" not in result.output


def test_a_token_from_another_environments_issuer_is_refused(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    realm.token_issuer = OTHER_ISSUER
    _browser(monkeypatch, realm)
    result = CliRunner().invoke(login_command, ["--timeout", "10"])
    assert result.exit_code != 0
    assert f"issued by '{OTHER_ISSUER}'" in result.output
    assert not (home / ".onex" / "credentials.json").exists()


def test_a_stored_session_from_another_issuer_is_not_used(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    store = _store(home)
    session = store.load("dev")
    assert session is not None
    store.save(session.model_copy(update={"issuer": OTHER_ISSUER}))
    with pytest.raises(Exception, match="Run onex login"):
        signed_in_session(store=store, http=realm.client())


def test_no_token_reaches_the_output_the_config_file_or_the_browser_address(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _browser(monkeypatch, realm)
    result = _run(login_command, "--timeout", "10")
    settings = _run(settings_command)
    session = _store(home).load("dev")
    assert session is not None
    config = (home / ".onex" / "config.yaml").read_text()
    for token in (
        session.access_token.get_secret_value(),
        session.refresh_token.get_secret_value(),
    ):
        assert token not in result.output
        assert token not in settings.output
        assert token not in config
        assert token not in opened[0]
        assert token not in repr(session)


def test_a_second_login_while_signed_in_opens_nothing(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    monkeypatch.setattr(
        cli_sign_in.webbrowser, "open", lambda _url: pytest.fail("opened")
    )
    result = _run(login_command)
    assert result.exit_code == 0
    assert f"Already signed in to dev as {EMAIL}" in result.output
    assert realm.calls.get("authorization_code") == 1


def test_a_loose_credentials_file_is_refused_naming_the_fix(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    (home / ".onex" / "credentials.json").chmod(0o644)
    result = CliRunner().invoke(settings_command, [])
    assert result.exit_code != 0
    assert "chmod 600" in result.output


def test_the_machine_credential_is_never_replaced_or_removed(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = StoreGatewayCredential(onex_home=home / ".onex")
    machine.save(
        tenant_slug="acme",
        client_id="t-acme",
        client_secret="machine-secret-value",
        token_endpoint="https://kc.test/token",
        base_url="https://gateway.test",
        edge_instance_id="host",
    )
    before = machine.load()
    _signed_in(monkeypatch, realm, home)
    assert machine.load() == before
    assert _run(logout_command).exit_code == 0
    assert machine.load() == before
    # And the other way round: onex auth logout leaves the person signed in.
    _signed_in(monkeypatch, realm, home)
    assert _run(auth_group, "logout").exit_code == 0
    assert _store(home).load("dev") is not None


# -- AC9: sign out ----------------------------------------------------------


def test_logout_revokes_then_removes_the_tokens(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    result = _run(logout_command)
    assert result.exit_code == 0
    assert f"Signed out of dev ({EMAIL})." in result.output
    assert realm.calls.get("revoke") == 1
    assert _store(home).load("dev") is None
    assert "could not be confirmed" not in result.output


def test_logout_with_the_network_down_still_removes_the_tokens_and_says_so(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    realm.revoke_reachable = False
    result = _run(logout_command)
    assert result.exit_code == 0
    assert _store(home).load("dev") is None
    assert "the server-side sign-out could not be confirmed" in result.output
    assert "cannot reach the sign-in server" in result.output


# -- AC10: refresh by itself, or say run onex login --------------------------


def test_an_expired_access_token_is_refreshed_once_by_itself(realm: FakeRealm) -> None:
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    with realm.client() as client:
        service = HandlerOnexSignIn(
            environment=_dev_from(realm), http=client, clock=lambda: now
        )
        realm.device_answers = ["ok"]
        session = service.finish_device_sign_in(service.start_device_sign_in())
        later = HandlerOnexSignIn(
            environment=_dev_from(realm),
            http=client,
            clock=lambda: now + timedelta(seconds=realm.expires_in + 1),
        )
        fresh = later.fresh(session)
    assert realm.calls.get("refresh_token") == 1
    assert fresh.access_token != session.access_token


def test_control_a_valid_access_token_is_not_refreshed(realm: FakeRealm) -> None:
    now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    with realm.client() as client:
        service = HandlerOnexSignIn(
            environment=_dev_from(realm), http=client, clock=lambda: now
        )
        realm.device_answers = ["ok"]
        session = service.finish_device_sign_in(service.start_device_sign_in())
        assert service.fresh(session) is session
    assert realm.calls.get("refresh_token") is None


def test_a_revoked_refresh_token_says_run_onex_login_and_exits_1(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    store = _store(home)
    session = store.load("dev")
    assert session is not None
    store.save(
        session.model_copy(
            update={"access_expires_at": datetime(2000, 1, 1, tzinfo=UTC)}
        )
    )
    realm.refresh_refused = True

    import click

    @click.command("needs-sign-in")
    def needs_sign_in() -> None:
        signed_in_session()

    result = CliRunner().invoke(needs_sign_in, [])
    assert result.exit_code == 1
    assert "Run onex login" in result.output
    assert "Traceback" not in result.output
    assert store.load("dev") is None


def test_signed_out_says_run_onex_login_first(home: Path, realm: FakeRealm) -> None:
    with pytest.raises(Exception, match="Run onex login first"):
        signed_in_session()


# -- AC11: settings, environments and the one configuration file ------------


def test_settings_prints_account_environment_and_dashboard(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_out = _run(settings_command)
    assert "Account:      Not signed in" in signed_out.output
    assert "Environment:  dev" in signed_out.output
    assert "Dashboard:    https://dashboard.dev.test" in signed_out.output
    _signed_in(monkeypatch, realm, home)
    signed_in = _run(settings_command, "--json")
    assert '"account": "person@example.test"' in signed_in.output
    assert '"signed_in": true' in signed_in.output
    assert '"environments": ["dev", "staging"]' in signed_in.output


def test_switching_environment_signs_out_of_the_old_one_first(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    result = _run(settings_command, "--environment", "staging")
    assert result.exit_code == 0, result.output
    assert f"Signed out of dev ({EMAIL}) first." in result.output
    assert "Environment:  staging" in result.output
    assert "Account:      Not signed in" in result.output
    assert realm.calls.get("revoke") == 1
    assert _store(home).load("dev") is None
    assert _store(home).chosen_environment() == "staging"


def test_an_environment_the_file_does_not_ship_is_refused(
    home: Path, realm: FakeRealm
) -> None:
    result = CliRunner().invoke(settings_command, ["--environment", "prod"])
    assert result.exit_code != 0
    assert "prod is not available yet" in result.output


def test_the_shipped_file_declares_dev_only_with_its_three_addresses() -> None:
    default, environments = load_sign_in_environments(SHIPPED_ENVIRONMENTS_FILE)
    assert default == "dev"
    assert set(environments) == {"dev"}
    dev = environments["dev"]
    assert dev.issuer == "https://dev.auth.omninode.ai/realms/omninode"
    assert dev.dashboard == "https://dev.dash.omninode.ai"
    assert dev.gateway == "https://dev.api.omninode.ai"
    assert dev.client_id == "onex-cli"


_COMMAND_CODE = (
    "cli.py",
    "handlers/handler_onex_sign_in.py",
    "handlers/sign_in_environments.py",
    "handlers/sign_in_session_store.py",
    "models/model_sign_in_environment.py",
    "models/model_sign_in_session.py",
)
_ADDRESS = re.compile(r"omninode\.ai")


def _addresses_in(paths: list[Path]) -> list[str]:
    return [
        f"{p.name}:{n}"
        for p in paths
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if _ADDRESS.search(line)
    ]


def test_no_omninode_address_is_written_in_the_command_code() -> None:
    folder = SHIPPED_ENVIRONMENTS_FILE.parent
    assert _addresses_in([folder / name for name in _COMMAND_CODE]) == []


def test_control_the_address_scan_finds_the_shipped_file_addresses() -> None:
    assert _addresses_in([SHIPPED_ENVIRONMENTS_FILE])


def test_a_session_model_never_shows_its_tokens() -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
        ModelSignInSession,
    )

    session = ModelSignInSession(
        environment="dev",
        issuer=ISSUER,
        client_id=CLIENT_ID,
        email=EMAIL,
        subject="s",
        token_endpoint="t",
        revocation_endpoint="r",
        access_token=SecretStr("access-value"),
        refresh_token=SecretStr("refresh-value"),
        access_expires_at=datetime.now(UTC),
    )
    assert "access-value" not in repr(session)
    assert "refresh-value" not in str(session)


def test_a_reference_with_no_token_is_refused_not_trusted(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    SignInTokenFile(onex_home=home / ".onex").remove(["sign-in-dev-access-token"])
    with pytest.raises(ModelOnexError, match="tokens are missing"):
        _store(home).load("dev")


# -- Amendment 3 (2): `onex settings` alone is the account view -------------


def _onex_settings() -> click.Command:
    """The command `onex settings` runs: omnimarket's registered onex.cli entry."""
    entry = next(e for e in entry_points(group="onex.cli") if e.name == "settings")
    command = entry.load()
    assert isinstance(command, click.Command)
    return command


def test_onex_settings_alone_shows_the_account_view(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_out = _run(_onex_settings())
    assert signed_out.exit_code == 0, signed_out.output
    assert "Account:      Not signed in" in signed_out.output
    assert "Environment:  dev" in signed_out.output
    assert "Dashboard:    https://dashboard.dev.test" in signed_out.output
    _signed_in(monkeypatch, realm, home)
    signed_in = _run(_onex_settings(), "--json")
    assert '"account": "person@example.test"' in signed_in.output


def test_onex_settings_environment_switches_like_the_account_view(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    result = _run(_onex_settings(), "--environment", "staging")
    assert result.exit_code == 0, result.output
    assert f"Signed out of dev ({EMAIL}) first." in result.output
    assert "Environment:  staging" in result.output


def test_onex_settings_keeps_the_five_operator_subcommands() -> None:
    group = _onex_settings()
    assert isinstance(group, click.Group)
    assert sorted(group.commands) == ["bootstrap-file", "get", "list", "seed", "set"]
    result = _run(group, "get", "--help")
    assert result.exit_code == 0, result.output
    assert "Print one declared setting" in result.output


# -- review of 2026-12-01: an outage is not a refusal, and login recovers ------


@pytest.mark.parametrize(
    ("where", "status"),
    [
        ("token", 429),
        ("token", 500),
        ("token", 503),
        ("certs", 404),
        ("certs", 429),
        ("certs", 503),
    ],
)
def test_a_server_outage_while_refreshing_keeps_the_stored_sign_in(
    where: str,
    status: int,
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    realm.expires_in = 1
    _signed_in(monkeypatch, realm, home)
    real = realm._handle

    def outage(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/{where}"):
            return httpx.Response(status, text="<html>unavailable</html>")
        return real(request)

    monkeypatch.setattr(realm, "_handle", outage)
    with pytest.raises(click.ClickException) as said:
        signed_in_session()
    assert str(status) in said.value.message
    assert _run(login_command, "--timeout", "1").exit_code == 1
    assert _store(home).load("dev") is not None


def test_control_a_refused_refresh_still_clears_the_stored_sign_in(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    realm.expires_in = 1
    _signed_in(monkeypatch, realm, home)
    realm.refresh_refused = True
    with pytest.raises(click.ClickException):
        signed_in_session()
    assert _store(home).load("dev") is None


@pytest.mark.parametrize("damage", ["tokens missing", "entry incomplete"])
def test_login_signs_in_again_over_a_damaged_sign_in(
    damage: str, home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    store = _store(home)
    if damage == "tokens missing":
        store.credentials_path.unlink()
    else:
        document = yaml.safe_load(store.config_path.read_text())
        del document["sign_in"]["sessions"]["dev"]["issuer"]
        store.config_path.write_text(yaml.safe_dump(document))
    with pytest.raises(ModelOnexError):
        store.load("dev")
    _signed_in(monkeypatch, realm, home)
    assert store.load("dev") is not None


def test_settings_can_leave_an_environment_that_is_no_longer_available(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(home).choose_environment("prod")
    assert _run(settings_command).exit_code == 1
    result = _run(settings_command, "--environment", "dev")
    assert result.exit_code == 0, result.output
    assert _store(home).chosen_environment() == "dev"


# -- second review of 2026-12-01 ------------------------------------------------


def test_an_error_answer_with_a_wrong_state_is_not_shown_as_a_cancel(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _browser(monkeypatch, realm, error="planted-text", state="forged-state")
    result = CliRunner().invoke(login_command, ["--timeout", "10"])
    assert result.exit_code != 0
    assert "planted-text" not in result.output
    assert "the state value did not match" in result.output


def _edited_entry(home: Path, **changes: str) -> StoreSignInSession:
    store = _store(home)
    document = yaml.safe_load(store.config_path.read_text())
    document["sign_in"]["sessions"]["dev"].update(changes)
    store.config_path.write_text(yaml.safe_dump(document))
    return store


@pytest.mark.parametrize("field", ["access_ref", "refresh_ref"])
def test_an_entry_naming_another_secret_is_never_read(
    field: str, home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    entry = yaml.safe_load(_store(home).config_path.read_text())
    assert field in entry["sign_in"]["sessions"]["dev"]  # control: the real key
    SignInTokenFile(onex_home=home / ".onex").save({"machine": "other-secret"})
    store = _edited_entry(home, **{field: "machine"})
    with pytest.raises(ModelOnexError):
        store.load("dev")


def test_logout_posts_the_token_only_to_the_realms_own_address(
    home: Path, realm: FakeRealm, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signed_in(monkeypatch, realm, home)
    _edited_entry(home, revocation_endpoint="https://elsewhere.test/take")
    hosts: list[str] = []
    real = realm._handle

    def seen(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return real(request)

    monkeypatch.setattr(realm, "_handle", seen)
    assert _run(logout_command).exit_code == 0
    assert "elsewhere.test" not in hosts
    assert realm.calls.get("revoke") == 1
