# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Opening the local dashboard never puts its token on a command line (OMN-25070).

The browser command's arguments can be read by every user of the machine.

Failure modes:
  O1 the opened address carries the token
  O2 the code in the address works a second time
  O3 an unused code still works later
  O4 a code is given to someone without the token, or for a token in the address
  O5 a code reads data by itself, or a wrong code opens the page
  O6 a server from before this is opened with the token instead of being refused
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnimarket.nodes.node_local_dashboard_serve_effect.handlers import (
    handler_local_dashboard_serve as serve,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_setup_dashboard as setup,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_dashboard_process import (
    ModelSetupDashboardProcess,
)

pytestmark = pytest.mark.unit

TOKEN = "planted-token-that-must-not-be-in-an-address"
PORT = 45678
HTML = {"accept": "text/html"}
BEARER = {"authorization": f"Bearer {TOKEN}"}


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    found = _Clock()
    monkeypatch.setattr(serve.time, "monotonic", found)
    return found


@pytest.fixture
def page() -> TestClient:
    app = FastAPI()

    @app.get("/")
    def home() -> dict[str, str]:
        return {"page": "home"}

    @app.get("/projections")
    def rows() -> dict[str, str]:
        return {"rows": "private"}

    serve.require_local_access(app, token=TOKEN, port=PORT)
    return TestClient(app, base_url=f"http://127.0.0.1:{PORT}", follow_redirects=False)


def _code(page: TestClient) -> str:
    answer = page.post("/local-open", headers=BEARER)
    assert answer.status_code == 200, answer.text
    return str(answer.json()["code"])


def test_o1_o2_the_code_opens_the_page_once(page: TestClient, clock: _Clock) -> None:
    code = _code(page)
    assert TOKEN not in code
    first = page.get("/", params={"open": code}, headers=HTML)
    assert first.status_code == 303
    assert first.headers["location"] == "/"
    assert "httponly" in first.headers["set-cookie"].lower()
    assert page.get("/projections").json() == {"rows": "private"}
    page.cookies.clear()
    again = page.get("/", params={"open": code}, headers=HTML)
    assert again.status_code != 303
    assert "set-cookie" not in again.headers


def test_o3_an_unused_code_expires(page: TestClient, clock: _Clock) -> None:
    code = _code(page)
    clock.now += 61
    late = page.get("/", params={"open": code}, headers=HTML)
    assert "set-cookie" not in late.headers


@pytest.mark.parametrize(
    ("headers", "params"),
    [({}, {}), ({"authorization": "Bearer wrong"}, {}), ({}, {"token": TOKEN})],
)
def test_o4_only_the_token_in_a_header_gets_a_code(
    page: TestClient, headers: dict[str, str], params: dict[str, str]
) -> None:
    answer = page.post("/local-open", headers=headers, params=params)
    assert answer.status_code in (401, 403), answer.text
    assert "code" not in answer.json()


def test_o4_another_page_gets_no_code(page: TestClient) -> None:
    headers = {**BEARER, "origin": "http://evil.test"}
    assert page.post("/local-open", headers=headers).status_code == 403


def test_o5_a_code_reads_nothing_and_a_wrong_one_opens_nothing(
    page: TestClient, clock: _Clock
) -> None:
    code = _code(page)
    assert page.get("/projections", params={"open": code}).status_code == 401
    wrong = page.get("/", params={"open": "x" + code}, headers=HTML)
    assert "set-cookie" not in wrong.headers
    assert page.get("/", params={"open": code}, headers=HTML).status_code == 303


def _setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: httpx.Response
) -> setup.HandlerSetupDashboard:
    class Store:
        db_path = tmp_path / "x.sqlite"

        async def get_secret(self, _ref: str) -> str:
            return TOKEN

    handler = setup.HandlerSetupDashboard(onex_home=tmp_path, store=Store())
    record = ModelSetupDashboardProcess(
        pid=4242,
        process_stamp="s",
        url=f"http://127.0.0.1:{PORT}",
        credential_ref="setup.dashboard.session",
        tenant_id="t",
    )
    monkeypatch.setattr(handler, "_read", lambda: record)
    monkeypatch.setattr(handler, "_ready", lambda _record: True)
    real = httpx.Client

    def client(**kwargs: object) -> httpx.Client:
        return real(transport=httpx.MockTransport(lambda _r: answer))

    monkeypatch.setattr(setup.httpx, "Client", client)
    return handler


def test_o1_the_address_given_to_the_browser_has_no_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler = _setup(
        monkeypatch, tmp_path, httpx.Response(200, json={"code": "one-use"})
    )
    found = handler.open_address()
    assert found is not None
    assert found[1].get_secret_value() == f"http://127.0.0.1:{PORT}/?open=one-use"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, json={}),
        httpx.Response(405),
        httpx.Response(200, json={}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=["code"]),
    ],
)
def test_o6_a_server_that_gives_no_code_is_not_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: httpx.Response
) -> None:
    handler = _setup(monkeypatch, tmp_path, answer)
    with pytest.raises((RuntimeError, ValueError)):
        handler.open_address()
