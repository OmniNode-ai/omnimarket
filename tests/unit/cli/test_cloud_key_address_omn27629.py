# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC16: a provider key is saved at the address the cloud really has.

Until now the command used an address that only the runtime has, and its tests used that
runtime as the gateway, so they passed. Here the real command runs against a stand-in
written from onex-api. Failure modes, written before the code:

  A1  the key goes to an address the server does not have
  A2  the old address is tried too, so the key travels to a second place
  A3  the request holds a field that the server refuses, such as ``tenant``
  A4  ``--tenant`` names another team, and the key is stored for the signed-in one
  A5  ``--tenant`` names the signed-in team and is refused all the same
  A6  the reason in ``detail.message`` is dropped
  A7  the reason in a list, for a wrong field, is dropped
  A8  a refusal without a usable reason stops onex, or shows machine text
  A9  the server repeats the key in its reason
      (for the page and the log: test_key_in_cloud_too_omn27629.py, K7)
  A10 the page shows the reason's code in place of the reason (the same file, K23)
  A11 a reason that ends in a full stop gets a second one
  A12 a good save is reported as a failure, or the key is printed

Amendment 18, an answer that is lost after the key may have left this computer:

  L1  onex says that nothing was stored, although the key may be stored
  L2  a success that onex cannot read stops it, or is called a refusal
  L3  a connection that was never made is called a lost answer
  L4  a refusal with a reason, or a 4xx without one, is called a lost answer
  L5  onex sends the key a second time by itself

Amendment 20, the cloud answers 503, which it also does after it stored the key:

  C1  with the server's reason, it is called "nothing was stored"
  C2  without a usable reason, the same
  C3  the person reads that the gateway did not answer
  C6  a refusal, such as 401 or 422, is called "may or may not be saved" (A6 to A9)
  C7  so is a 500 with a reason (L4), or a connection that was never made (L3)
  C8  onex sends the key a second time by itself
  C9  the server repeats the key in its reason, and it is printed or logged
      (for the page: test_key_in_cloud_too_omn27629.py, K26)
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner, Result
from fastapi import Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import SecretStr

from omnimarket.cli import cli_secret
from tests.unit.cli.onex_api_stand_in import KEYS_PATH, OnexApiStandIn

pytestmark = pytest.mark.unit

_VALUE = "placeholder-provider-key"
_CLOUD_KEY = "placeholder-gateway-key"
_TEAM_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_URL = "http://gateway"


@pytest.fixture
def cloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[OnexApiStandIn]:
    """A computer whose stored cloud key signs in the team ``my-team``."""
    monkeypatch.setenv("HOME", str(tmp_path))
    StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
        tenant_slug="my-team", api_key=_CLOUD_KEY, base_url=_URL
    )
    server = OnexApiStandIn({_CLOUD_KEY: _TEAM_ID})
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: False)
    with TestClient(server.app, base_url=_URL, raise_server_exceptions=False) as client:
        monkeypatch.setattr(
            cli_secret,
            "_signed_in_gateway",
            lambda: (_URL, SecretStr(_CLOUD_KEY), client),
        )
        yield server


def _register(*extra: str, provider: str = "openrouter") -> Result:
    return CliRunner().invoke(
        cli_secret.secret_group,
        ["register-tenant-key", provider, "--model", "m/chosen", *extra],
        input=f"{_VALUE}\n",
    )


def test_a1_a2_a12_the_key_is_stored_for_the_team_with_one_request(
    cloud: OnexApiStandIn,
) -> None:
    result = _register()
    assert result.exit_code == 0, result.output
    shown = json.loads(result.output)
    ref = shown["api_key_ref"]
    assert ref.startswith(f"cred_{_TEAM_ID}_openrouter_")
    assert shown["models"] == ["m/chosen"]
    assert cloud.store.secrets == {ref: _VALUE}
    assert [path for path, _body in cloud.arrived] == [KEYS_PATH]
    assert _VALUE not in result.output


def test_a3_every_option_reaches_the_server_in_a_form_it_takes(
    cloud: OnexApiStandIn,
) -> None:
    result = _register(
        *("--tenant", "my-team", "--name", "work"),
        *("--expires", "2099-01-01", "--expected-version", "3"),
    )
    assert result.exit_code == 0, result.output
    ((_path, body),) = cloud.arrived
    sent = json.loads(body)
    assert sent["name"] == "work"
    assert sent["expected_version"] == 3
    assert sent["expires_at"].startswith("2099-01-01")


@pytest.mark.parametrize("other", ["their-team", _TEAM_ID], ids=["name", "id"])
def test_a4_a_key_for_another_team_is_not_sent(
    cloud: OnexApiStandIn, other: str
) -> None:
    """A team's id is refused too: this computer knows only its name."""
    result = _register("--tenant", other)
    assert result.exit_code == 1
    assert cloud.arrived == []
    assert "my-team" in result.output, result.output
    assert other in result.output
    assert "Nothing was sent." in result.output


def test_a5_naming_the_signed_in_team_changes_nothing(cloud: OnexApiStandIn) -> None:
    result = _register("--tenant", "my-team")
    assert result.exit_code == 0, result.output
    assert list(cloud.store.secrets.values()) == [_VALUE]


def test_a6_a11_the_person_reads_why_the_key_was_refused(
    cloud: OnexApiStandIn,
) -> None:
    cloud.provider = {"outcome": "rejected", "http_status": 401}
    result = _register()
    assert result.exit_code == 1
    assert (
        "openrouter refused that key when asked which models it can use. Copy the "
        "whole key from the provider's key page and try again. Nothing was stored."
    ) in " ".join(result.output.split())
    assert cloud.store.secrets == {}


def test_a7_a_wrong_field_is_named_by_the_server(cloud: OnexApiStandIn) -> None:
    result = _register(provider="no-such-provider")
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert (
        "the gateway refused the key: 'no-such-provider' is not a provider" in said
    ), said
    assert said.endswith("Nothing was stored.")
    assert _VALUE not in said


@pytest.mark.parametrize(
    "body",
    [
        '{"detail": {"code": "X"}}',
        '{"detail": {"message": null}}',
        '{"detail": {"message": {"a": 1}}}',
        '{"detail": []}',
        '{"detail": [7]}',
        '{"detail": ""}',
        '{"detail": null}',
        "[1]",
        "null",
        "<html>Bad gateway</html>",
        "",
    ],
)
def test_a8_a_refusal_without_a_reason_names_its_status(
    cloud: OnexApiStandIn, body: str
) -> None:
    cloud.instead = Response(body, status_code=422, media_type="application/json")
    result = _register()
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.output.strip() == (
        "Error: the gateway refused the key: HTTP 422. Nothing was stored."
    )


@pytest.mark.parametrize(
    "detail",
    [f"{_VALUE} is wrong", {"message": f"{_VALUE} is wrong"}],
    ids=["text", "message"],
)
def test_a9_a_key_in_the_reason_is_not_printed(
    cloud: OnexApiStandIn, detail: object
) -> None:
    cloud.instead = JSONResponse({"detail": detail}, status_code=422)
    result = _register()
    assert result.output.strip() == (
        "Error: the gateway refused the key: [key] is wrong. Nothing was stored."
    )


LOST = (
    "Error: the gateway did not answer, so the key may or may not be saved. Look at "
    "Provider API Keys on the web before you run this again."
)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, "Internal Server Error"),
        (502, "<html>Bad gateway</html>"),
        (504, ""),
        (201, "<html>Welcome</html>"),
        (201, ""),
        (201, "[]"),
        (200, '{"api_key_ref": "ref-1"}'),
    ],
)
def test_l1_l2_l5_no_clear_answer_is_not_called_nothing_stored(
    cloud: OnexApiStandIn, status: int, body: str
) -> None:
    cloud.instead = Response(body, status_code=status)
    result = _register()
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.output.strip() == LOST
    assert len(cloud.arrived) == 1


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (httpx.ReadTimeout, LOST),
        (httpx.ReadError, LOST),
        (httpx.WriteError, LOST),
        (httpx.WriteTimeout, LOST),
        (httpx.RemoteProtocolError, LOST),
        (httpx.ConnectError, "(ConnectError); nothing was stored."),
        (httpx.ConnectTimeout, "(ConnectTimeout); nothing was stored."),
        (httpx.ProxyError, "(ProxyError); nothing was stored."),
    ],
)
def test_l1_l3_l5_only_an_open_connection_can_lose_an_answer(
    monkeypatch: pytest.MonkeyPatch, error: type[httpx.TransportError], said: str
) -> None:
    tries: list[httpx.Request] = []

    def break_off(request: httpx.Request) -> httpx.Response:
        tries.append(request)
        raise error("broken", request=request)

    client = httpx.Client(transport=httpx.MockTransport(break_off))
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: False)
    monkeypatch.setattr(
        cli_secret, "_signed_in_gateway", lambda: (_URL, SecretStr(_CLOUD_KEY), client)
    )
    result = _register()
    assert result.exit_code == 1
    assert result.output.strip().endswith(said), result.output
    assert len(tries) == 1


UNFINISHED = (
    "Error: the gateway could not finish saving the key, so it may or may not be "
    "saved. Look at Provider API Keys on the web before you run this again."
)


@pytest.mark.parametrize(
    "body",
    [
        '{"detail": "failed to register inference credential"}',
        '{"detail": {"message": "failed to register inference credential"}}',
        f'{{"detail": "{_VALUE} was not registered"}}',
        '{"detail": null}',
        "<html>Service unavailable</html>",
        "",
    ],
    ids=["reason", "message", "echoes_the_key", "no_reason", "web_page", "empty"],
)
def test_c1_c2_c3_c8_c9_a_503_says_that_the_key_may_be_saved(
    cloud: OnexApiStandIn, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    cloud.instead = Response(body, status_code=503)
    result = _register()
    assert result.exit_code == 1
    assert result.output.strip() == UNFINISHED
    assert len(cloud.arrived) == 1
    assert _VALUE not in caplog.text


def test_l4_a_server_that_says_why_has_answered(cloud: OnexApiStandIn) -> None:
    cloud.instead = JSONResponse(
        {"detail": "failed to register inference credential"}, status_code=500
    )
    assert _register().output.strip() == (
        "Error: the gateway refused the key: failed to register inference "
        "credential. Nothing was stored."
    )


def test_the_stand_in_has_no_other_address(cloud: OnexApiStandIn) -> None:
    """The address that hid this fault must not come back through the stand-in."""
    client: Any = cli_secret._signed_in_gateway()[2]
    answer = client.post(
        "/v1/workflows/tenant-keys", json={}, headers={"x-api-key": _CLOUD_KEY}
    )
    assert answer.status_code == 404
