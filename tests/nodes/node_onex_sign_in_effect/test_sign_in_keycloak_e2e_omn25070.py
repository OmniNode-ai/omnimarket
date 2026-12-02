# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex login`` / ``onex logout`` end to end against a real Keycloak (OMN-25070 AC8, AC9, AC13).

The Keycloak is a local container started from the realm seed: the realm
import in docker/keycloak/omninode-realm.json, then scripts/seed-keycloak-clients.py
reconciling docker/keycloak/desired-clients.json with ``--environment dev``,
which is where the onex-cli client comes from. Never the live dev realm.

Every ``onex`` here is a real subprocess with its own empty HOME, reading the
environments from a file that names the local issuer. The browser flow is the
real ``webbrowser`` module running ``$BROWSER`` (keycloak_form_browser.py,
which fills Keycloak's own pages); the code flow is approved on Keycloak's own
verification page by the same driver.

Set ONEX_SIGN_IN_E2E_KEYCLOAK (for example http://127.0.0.1:28480) and
ONEX_SIGN_IN_E2E_ADMIN_PASSWORD to run; the run script that starts the
container prints both. Without them every test here is skipped with that reason.
They are release proofs (marked release_proof): the ordinary test splits leave
them out, and the Release Proof job runs them and lists each skip with its reason.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.nodes.node_onex_sign_in_effect.keycloak_form_browser import approve

KEYCLOAK = os.environ.get("ONEX_SIGN_IN_E2E_KEYCLOAK", "")
ADMIN_PASSWORD = os.environ.get("ONEX_SIGN_IN_E2E_ADMIN_PASSWORD", "")
REALM = "omninode"
CLIENT_ID = "onex-cli"
DRIVER = Path(__file__).with_name("keycloak_form_browser.py")
REPO = Path(__file__).resolve().parents[3]

pytestmark = [
    pytest.mark.integration,
    pytest.mark.release_proof,
    pytest.mark.skipif(
        not (KEYCLOAK and ADMIN_PASSWORD),
        reason="needs ONEX_SIGN_IN_E2E_KEYCLOAK and ONEX_SIGN_IN_E2E_ADMIN_PASSWORD",
    ),
]


def _issuer() -> str:
    return f"{KEYCLOAK}/realms/{REALM}"


def _admin_token() -> str:
    response = httpx.post(
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": "admin",
            "password": ADMIN_PASSWORD,
        },
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


@pytest.fixture(scope="module")
def person() -> Iterator[dict[str, str]]:
    """A verified test account, made through the admin API and deleted after."""
    token = _admin_token()
    name = f"onex-e2e-{secrets.token_hex(4)}"
    account = {
        "username": name,
        "email": f"{name}@example.test",
        "password": secrets.token_urlsafe(16),
    }
    headers = {"Authorization": f"Bearer {token}"}
    created = httpx.post(
        f"{KEYCLOAK}/admin/realms/{REALM}/users",
        headers=headers,
        json={
            "username": name,
            "email": account["email"],
            "firstName": "Onex",
            "lastName": "Tester",
            "enabled": True,
            "emailVerified": True,
            "credentials": [
                {"type": "password", "value": account["password"], "temporary": False}
            ],
        },
    )
    assert created.status_code == 201, created.text
    user_id = created.headers["location"].rsplit("/", 1)[-1]
    yield account
    httpx.delete(
        f"{KEYCLOAK}/admin/realms/{REALM}/users/{user_id}",
        headers={"Authorization": f"Bearer {_admin_token()}"},
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    environments = tmp_path / "environments.yaml"
    environments.write_text(
        "default_environment: dev\n"
        "environments:\n"
        "  dev:\n"
        f"    issuer: {_issuer()}\n"
        f"    client_id: {CLIENT_ID}\n"
        "    dashboard: https://dashboard.e2e.test\n"
        "    dashboard_sign_in: https://dashboard.e2e.test/auth/login\n"
        "    gateway: https://gateway.e2e.test\n"
    )
    (tmp_path / "home").mkdir()
    return tmp_path


def _env(home: Path, person: dict[str, str], **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home / "home"),
        "ONEX_ENVIRONMENTS_FILE": str(home / "environments.yaml"),
        # The sign-in commands are customer commands; until the omnibase_core
        # surface table that lists them is released, the switch shows them.
        "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
        "ONEX_E2E_USERNAME": person["username"],
        "ONEX_E2E_PASSWORD": person["password"],
        "NO_PROXY": "",
    }
    env.update(extra)
    return env


def _onex(
    home: Path, person: dict[str, str], *args: str, **extra: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "omnibase_core.cli.cli_commands", *args],
        env=_env(home, person, **extra),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        cwd=REPO,
    )


def _browser_login(
    home: Path, person: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return _onex(
        home,
        person,
        "login",
        "--timeout",
        "60",
        DISPLAY=":0",
        ONEX_E2E_CALLBACK_LOG=str(home / "callback.log"),
        BROWSER=f"{sys.executable} {DRIVER} %s &",
    )


def _stored(home: Path) -> tuple[dict[str, object], dict[str, str], int]:
    import yaml

    onex = home / "home" / ".onex"
    config = yaml.safe_load((onex / "config.yaml").read_text())
    credentials = onex / "credentials.json"
    return (
        config,
        json.loads(credentials.read_text()),
        stat.S_IMODE(credentials.stat().st_mode),
    )


def _refresh(refresh_token: str) -> httpx.Response:
    return httpx.post(
        f"{_issuer()}/protocol/openid-connect/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLIENT_ID,
        },
    )


def _assert_no_token_leaked(
    result: subprocess.CompletedProcess[str], tokens: dict[str, str]
) -> None:
    for value in tokens.values():
        assert value not in result.stdout
        assert value not in result.stderr


# -- AC8 ---------------------------------------------------------------------


def test_browser_sign_in_against_keycloak_stores_a_working_session(
    home: Path, person: dict[str, str]
) -> None:
    result = _browser_login(home, person)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Signed in to dev as {person['email']}." in result.stdout
    # The browser itself was sent on to the dashboard, carrying nothing.
    log = home / "callback.log"
    for _ in range(50):
        if log.exists() and log.read_text():
            break
        time.sleep(0.1)
    assert log.read_text() == "303 https://dashboard.e2e.test/auth/login"
    config, tokens, mode = _stored(home)
    assert mode == 0o600
    entry = config["sign_in"]["sessions"]["dev"]
    assert entry["email"] == person["email"]
    assert entry["issuer"] == _issuer()
    assert set(tokens) == {"sign-in-dev-access-token", "sign-in-dev-refresh-token"}
    _assert_no_token_leaked(result, tokens)
    for value in tokens.values():
        assert value not in json.dumps(config)
    # The stored access token is a real one: Keycloak's userinfo answers with the account.
    userinfo = httpx.get(
        f"{_issuer()}/protocol/openid-connect/userinfo",
        headers={"Authorization": f"Bearer {tokens['sign-in-dev-access-token']}"},
    )
    assert userinfo.status_code == 200
    assert userinfo.json()["email"] == person["email"]
    # `onex settings` with no subcommand is the account view (Amendment 3),
    # run in its own process against the same stored session.
    settings = _onex(home, person, "settings")
    assert f"Account:      {person['email']}" in settings.stdout


def _reap(process: subprocess.Popen[str]) -> None:
    """Stop the login's process group if the test left it running."""
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)


def test_code_sign_in_against_keycloak_finishes_when_the_code_is_approved(
    home: Path, person: dict[str, str], request: pytest.FixtureRequest
) -> None:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnibase_core.cli.cli_commands",
            "login",
            "--no-browser",
        ],
        env=_env(home, person),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=REPO,
        start_new_session=True,
    )
    assert process.stdout is not None
    request.addfinalizer(lambda: _reap(process))
    complete = ""
    shown: list[str] = []
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        shown.append(line)
        if line.startswith("Or open "):
            complete = line.removeprefix("Or open ").strip()
            break
    assert complete.startswith(f"{_issuer()}/device"), "".join(shown)
    assert "enter the code" in "".join(shown)
    approve(complete, person["username"], person["password"])
    out, err = process.communicate(timeout=60)
    assert process.returncode == 0, out + err
    assert f"Signed in to dev as {person['email']}." in out
    _, tokens, mode = _stored(home)
    assert mode == 0o600
    assert _refresh(tokens["sign-in-dev-refresh-token"]).status_code == 200


# -- AC9 ---------------------------------------------------------------------


def test_logout_revokes_so_the_old_refresh_token_is_refused(
    home: Path, person: dict[str, str]
) -> None:
    assert _browser_login(home, person).returncode == 0
    _, tokens, _ = _stored(home)
    old_refresh = tokens["sign-in-dev-refresh-token"]
    result = _onex(home, person, "logout")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Signed out of dev ({person['email']})." in result.stdout
    assert "could not be confirmed" not in result.stdout
    config, tokens_after, _ = _stored(home)
    assert config["sign_in"]["sessions"] == {}
    assert tokens_after == {}
    refused = _refresh(old_refresh)
    assert refused.status_code == 400
    assert refused.json()["error"] == "invalid_grant"


def test_logout_with_the_network_blocked_removes_the_local_entry_and_says_so(
    home: Path, person: dict[str, str]
) -> None:
    assert _browser_login(home, person).returncode == 0
    _, tokens, _ = _stored(home)
    blocked = "http://127.0.0.1:9"  # discard port: nothing listens there
    result = _onex(
        home,
        person,
        "logout",
        HTTP_PROXY=blocked,
        HTTPS_PROXY=blocked,
        ALL_PROXY=blocked,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "the server-side sign-out could not be confirmed" in result.stdout
    config, tokens_after, _ = _stored(home)
    assert config["sign_in"]["sessions"] == {}
    assert tokens_after == {}
    # Control: the block really stopped the revoke, so Keycloak still honours the token.
    assert _refresh(tokens["sign-in-dev-refresh-token"]).status_code == 200


# -- AC13, on the local realm seeded with --environment dev -------------------


def test_device_authorization_for_onex_cli_answers_5_of_5_and_an_unknown_client_is_refused() -> (
    None
):
    endpoint = f"{_issuer()}/protocol/openid-connect/auth/device"
    # The client is PKCE S256, so Keycloak wants a challenge on the device request too.
    pkce = {
        "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
        "code_challenge_method": "S256",
    }
    answers = [
        httpx.post(endpoint, data={"client_id": CLIENT_ID, "scope": "openid", **pkce})
        for _ in range(5)
    ]
    assert [a.status_code for a in answers] == [200] * 5
    assert all(a.json().get("device_code") for a in answers)
    unknown = httpx.post(
        endpoint, data={"client_id": "onex-cli-unknown", "scope": "openid", **pkce}
    )
    assert unknown.status_code in (400, 401)
    assert "device_code" not in unknown.text
