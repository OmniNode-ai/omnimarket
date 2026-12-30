# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex dashboard open`` opens the hosted dashboard, never a local server.

Each test names the failure it catches:

* the command still starts or opens a 127.0.0.1 dashboard;
* the hosted address is typed into the code instead of read from configuration;
* a user who has not signed in is sent to a page that fails, or the browser opens;
* the not-signed-in message does not name ``onex login``.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, cast

import click
import httpx
import pytest
from click.testing import CliRunner
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.nodes.node_onex_setup_effect import cli_dashboard

pytestmark = pytest.mark.unit

_DEV = "https://dev.dash.omninode.ai"


class _SignedIn:
    def __init__(self, *, onex_home: Path) -> None:
        pass

    def load(self) -> object:
        return object()


class _SignedOut:
    def __init__(self, *, onex_home: Path) -> None:
        pass

    def load(self) -> object:
        raise ModelOnexError(message="no stored login", error_code="E")


def _config(home: Path, url: str | None) -> None:
    target = home / ".onex"
    target.mkdir(exist_ok=True)
    body = f"dashboard:\n  url: {url}\n" if url else "{}\n"
    (target / "config.yaml").write_text(body, encoding="utf-8")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    urls: list[str] = []
    monkeypatch.setenv("HOME", str(tmp_path))
    _config(tmp_path, _DEV)

    def launch(url: str, *args: Any, **kwargs: Any) -> int:
        urls.append(url)
        return 0

    monkeypatch.setattr(click, "launch", launch)
    monkeypatch.setattr(
        cli_dashboard, "browser_can_open", lambda **_k: True, raising=False
    )
    monkeypatch.setattr(cli_dashboard, "StoreGatewayCredential", _SignedIn)
    return urls


def test_open_opens_the_configured_hosted_address(opened: list[str]) -> None:
    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert result.exit_code == 0, result.output
    assert opened == [f"{_DEV}/"]


def test_open_reads_the_address_from_configuration(
    opened: list[str], tmp_path: Path
) -> None:
    _config(tmp_path, "https://stage.example.test")

    CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert opened == ["https://stage.example.test/"]


def test_open_with_no_configured_address_refuses_and_opens_nothing(
    opened: list[str], tmp_path: Path
) -> None:
    _config(tmp_path, None)

    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert result.exit_code != 0
    assert opened == []
    assert "dashboard.url" in result.output


def test_open_starts_no_local_server(
    opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_dashboard,
    )

    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("a local dashboard was touched")

    monkeypatch.setattr(handler_setup_dashboard.HandlerSetupDashboard, "apply", boom)
    monkeypatch.setattr(handler_setup_dashboard.HandlerSetupDashboard, "observe", boom)

    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert result.exit_code == 0, result.output
    assert "127.0.0.1" not in opened[0]


def test_not_signed_in_says_run_onex_login_and_opens_nothing(
    opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_dashboard, "StoreGatewayCredential", _SignedOut)

    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert result.exit_code != 0
    assert "onex login" in result.output
    assert opened == []


def test_a_correlation_id_opens_that_runs_workflow_page(opened: list[str]) -> None:
    result = CliRunner().invoke(
        cli_dashboard.dashboard_open, ["--correlation-id", "run&x=1"]
    )

    assert result.exit_code == 0, result.output
    parsed = urllib.parse.urlsplit(opened[0])
    assert parsed.path == "/workflow"
    assert urllib.parse.parse_qs(parsed.query) == {"correlation_id": ["run&x=1"]}


# -- OMN-25070: the sign-in onex stores is the one this command asks for --------
#
# D1 a person signed in with onex login is told to run onex login
# D2 the environment's own dashboard is ignored unless an address is typed in
# D3 an address in config.yaml no longer wins
# D4 a run's page opens on the wrong address, or the front page opens instead

_STAGE = "https://stage.example.test"


@pytest.fixture
def person(opened: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")  # signed in on DEV: `onex --dev`
    from datetime import UTC, datetime, timedelta

    from pydantic import SecretStr

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
        ModelSignInSession,
    )

    monkeypatch.setattr(cli_dashboard, "StoreGatewayCredential", _SignedOut)
    _config(tmp_path, None)
    dev = load_sign_in_environments()[1]["dev"]
    StoreSignInSession(onex_home=tmp_path / ".onex").save(
        ModelSignInSession(
            environment="dev",
            issuer=dev.issuer,
            client_id=dev.client_id,
            email="you@example.com",
            subject="s",
            token_endpoint=f"{dev.issuer}/token",
            revocation_endpoint=f"{dev.issuer}/revoke",
            access_token=SecretStr("a"),
            refresh_token=SecretStr("r"),
            access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )


@pytest.mark.usefixtures("person")
def test_d1_d2_a_signed_in_person_gets_the_environments_dashboard(
    opened: list[str],
) -> None:
    result = CliRunner().invoke(cli_dashboard.dashboard_open, ["--json"])

    assert result.exit_code == 0, result.output
    assert opened == [f"{_DEV}/auth/login"]


@pytest.mark.usefixtures("person")
def test_d3_an_address_in_config_still_wins(opened: list[str], tmp_path: Path) -> None:
    config = tmp_path / ".onex" / "config.yaml"
    config.write_text(config.read_text() + f"dashboard:\n  url: {_STAGE}\n")

    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])

    assert result.exit_code == 0, result.output
    assert opened == [f"{_STAGE}/"]


@pytest.mark.usefixtures("person")
def test_d4_a_signed_in_persons_run_opens_its_own_page(opened: list[str]) -> None:
    result = CliRunner().invoke(
        cli_dashboard.dashboard_open, ["--correlation-id", "run1"]
    )

    assert result.exit_code == 0, result.output
    assert opened == [f"{_DEV}/workflow?correlation_id=run1"]


@pytest.mark.parametrize("has_browser", [True, False])
def test_a_browser_that_cannot_open_leaves_the_address_to_copy(
    opened: list[str], monkeypatch: pytest.MonkeyPatch, has_browser: bool
) -> None:
    monkeypatch.setattr(cli_dashboard, "browser_can_open", lambda **_k: has_browser)
    monkeypatch.setattr(click, "launch", lambda url, **_k: opened.append(url) or 1)
    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])
    assert result.exit_code == 1
    assert f"{_DEV}/" in result.output
    assert len(opened) == int(has_browser)


def test_a_damaged_config_is_plain_words(opened: list[str], tmp_path: Path) -> None:
    (tmp_path / ".onex" / "config.yaml").write_text("a: [1\n")
    result = CliRunner().invoke(cli_dashboard.dashboard_open, [])
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "config.yaml" in result.output


# L1 --local opens the cloud page, or the local one without its token (a 401);
# L2 the token is printed; L3 a stopped one, or no browser, opens or prints it;
# L4 --local works with nobody signed in
_TOKEN = "local-token-value"


def _local(
    monkeypatch: pytest.MonkeyPatch, url: str | None, person: bool = True
) -> None:
    from pydantic import SecretStr

    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_dashboard,
    )

    secret = SecretStr(f"{url}/?token={_TOKEN}") if url else None
    monkeypatch.setattr(
        handler_setup_dashboard.HandlerSetupDashboard,
        "open_address",
        lambda _self, _run=None: (url, secret) if secret else None,
        raising=False,
    )
    monkeypatch.setattr(
        cli_dashboard,
        "signed_in_dashboard",
        lambda: (_DEV, f"{_DEV}/auth/login") if person else None,
    )


@pytest.mark.parametrize("args", [["--local"], ["--local", "--json"]])
def test_l1_l2_local_opens_with_the_token_and_prints_none(
    opened: list[str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    _local(monkeypatch, "http://127.0.0.1:5555")
    result = CliRunner().invoke(cli_dashboard.dashboard_open, args)
    assert result.exit_code == 0, result.output
    assert opened == [f"http://127.0.0.1:5555/?token={_TOKEN}"]
    assert _TOKEN not in result.output
    assert "http://127.0.0.1:5555" in result.output


@pytest.mark.parametrize("fails", ["stopped", "no browser", "launch", "signed out"])
def test_l3_l4_local_that_cannot_open_says_why_and_prints_no_token(
    opened: list[str], monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    _local(
        monkeypatch,
        None if fails == "stopped" else "http://127.0.0.1:5555",
        person=fails != "signed out",
    )
    monkeypatch.setattr(cli_dashboard, "sign_in_required", lambda: True)
    monkeypatch.setattr(
        cli_dashboard, "browser_can_open", lambda **_k: fails != "no browser"
    )
    if fails == "launch":
        monkeypatch.setattr(click, "launch", lambda _url, **_k: 1)
    result = CliRunner().invoke(cli_dashboard.dashboard_open, ["--local", "--json"])
    assert result.exit_code == 1
    assert opened == []
    assert _TOKEN not in result.output
    assert {
        "stopped": "not running",
        "no browser": "No browser",
        "launch": "No browser",
        "signed out": "onex login",
    }[fails] in result.output


def test_l1_the_local_page_accepts_the_address_open_gives_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
        require_local_access,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        HandlerSetupDashboard,
    )

    class Store:
        async def get_secret(self, _ref: str) -> str:
            return "a+b/c=&d"

    class Record:
        url, credential_ref = "http://127.0.0.1:5555", "r"

    owner = HandlerSetupDashboard(onex_home=tmp_path, store=cast(Any, Store()))
    monkeypatch.setattr(owner, "_read", lambda: Record())
    monkeypatch.setattr(owner, "_ready", lambda _r: True)
    app = FastAPI()
    require_local_access(app, token="a+b/c=&d", port=5555)
    app.get("/")(lambda: {"ok": True})
    client = TestClient(app, base_url="http://127.0.0.1:5555", follow_redirects=True)

    def asks(**_options: object) -> TestClient:
        return TestClient(app, base_url="http://127.0.0.1:5555")

    with monkeypatch.context() as patched:  # open asks this server, not the network
        patched.setattr(httpx, "Client", asks)
        found = owner.open_address()
    assert found is not None
    assert "a+b" not in repr(found)
    address = urllib.parse.unquote(found[1].get_secret_value())
    assert "a+b/c=&d" not in address  # the browser's command line shows it
    page = {"accept": "text/html"}
    bare = client.get("/", headers=page).text
    assert "needs this start's token" in bare
    assert "onex dashboard open --local" in bare
    answer = client.get(found[1].get_secret_value(), headers=page)
    assert answer.json() == {"ok": True}
    assert "token" not in str(answer.url)


@pytest.mark.parametrize("required", [True, False])
def test_open_local_asks_for_a_sign_in_only_where_one_is_required(
    monkeypatch: pytest.MonkeyPatch, required: bool
) -> None:
    """Someone already using onex, who never signs in, lost the local dashboard."""
    monkeypatch.setattr(cli_dashboard, "sign_in_required", lambda: required)
    monkeypatch.setattr(cli_dashboard, "signed_in_dashboard", lambda: None)
    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard"
        ".HandlerSetupDashboard.open_address",
        lambda _self, _run=None: None,
    )
    result = CliRunner().invoke(cli_dashboard.dashboard_open, ["--local"])
    assert result.exit_code != 0
    assert ("not signed in" in result.output) is required
    assert ("not running" in result.output) is not required


def _local_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, Any]:
    """The real access rules and owner, with the process record stubbed. Returns
    a browser for that server and the owner class, which asks it for a code."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
        require_local_access,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_dashboard,
    )

    class Store:
        async def get_secret(self, _ref: str) -> str:
            return _TOKEN

    class Record:
        url, credential_ref = "http://127.0.0.1:5555", "r"

    owner = handler_setup_dashboard.HandlerSetupDashboard
    monkeypatch.setattr(owner, "_read", lambda _self: Record())
    monkeypatch.setattr(owner, "_ready", lambda _self, _record: True)
    monkeypatch.setattr(
        handler_setup_dashboard,
        "HandlerSetupDashboard",
        lambda: owner(onex_home=tmp_path, store=cast(Any, Store())),
    )
    app = FastAPI()
    require_local_access(app, token=_TOKEN, port=5555)
    app.get("/")(lambda: {"page": "front"})
    app.get("/workflow")(lambda: {"page": "workflow"})

    def asks(**_options: object) -> TestClient:
        return TestClient(app, base_url=Record.url)

    monkeypatch.setattr(httpx, "Client", asks)
    monkeypatch.setattr(cli_dashboard, "sign_in_required", lambda: False)
    return TestClient(app, base_url=Record.url), owner


@pytest.mark.parametrize(
    "run_id",
    ["run1", "run&x=1#y", "//evil.example/x", "https://evil.example", "a\r\nb: c"],
)
def test_local_open_lands_on_that_runs_workflow_page_on_this_origin(
    opened: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    run_id: str,
) -> None:
    """OMN-26620: ``--local`` dropped the run id and opened the front page."""
    browser, _ = _local_server(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        cli_dashboard.dashboard_open,
        ["--local", "--json", "--correlation-id", f"  {run_id}  "],
    )
    assert result.exit_code == 0, result.output
    path = "/workflow?" + urllib.parse.urlencode({"correlation_id": run_id.strip()})
    assert json.loads(result.output) == {"opened": "http://127.0.0.1:5555" + path}
    [address] = opened
    assert address.startswith("http://127.0.0.1:5555/?")
    assert _TOKEN not in address
    first = browser.get(
        address, headers={"accept": "text/html"}, follow_redirects=False
    )
    assert first.status_code == 303
    assert first.headers["location"] == path
    assert "httponly" in first.headers["set-cookie"].lower()
    landed = browser.get(path, headers={"accept": "text/html"})
    assert landed.json() == {"page": "workflow"}


def test_local_open_without_a_run_still_lands_on_the_front_page(
    opened: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser, _ = _local_server(monkeypatch, tmp_path)
    result = CliRunner().invoke(cli_dashboard.dashboard_open, ["--local"])
    assert result.exit_code == 0, result.output
    first = browser.get(opened[0], follow_redirects=False)
    assert first.headers["location"] == "/"


def test_a_spent_or_unknown_code_does_not_redirect_to_a_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser, _ = _local_server(monkeypatch, tmp_path)
    answer = browser.get(
        "/?open=nope&correlation_id=run1",
        headers={"accept": "text/html"},
        follow_redirects=False,
    )
    assert answer.status_code == 200
    assert "needs this start's token" in answer.text


def test_local_open_refuses_a_blank_run_id(opened: list[str]) -> None:
    result = CliRunner().invoke(
        cli_dashboard.dashboard_open, ["--local", "--correlation-id", "   "]
    )
    assert result.exit_code == 2
    assert "--correlation-id must not be blank" in result.output
    assert opened == []


def test_an_earlier_local_server_is_replaced() -> None:
    """A server before this one ignores the run id, so onex starts a new one."""
    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
        DASHBOARD_PROTOCOL,
    )

    assert DASHBOARD_PROTOCOL == 3
