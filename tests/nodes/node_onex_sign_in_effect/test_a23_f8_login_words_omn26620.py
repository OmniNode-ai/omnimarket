# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f8, item 4 (AC134): `onex login` words.

Failure mode this catches: on a server error the onex CLI prints "sign-in failed:
the sign-in server for dev answered HTTP 503 at https://sign-in.test/realms/...",
an internal environment name and an address; a cancel prints an internal error
code (access_denied).
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_sign_in_effect.cli import login_command
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import FakeRealm
from tests.nodes.node_onex_sign_in_effect.test_sign_in_omn25070 import (  # noqa: F401
    _browser,
    home,
    realm,
)

pytestmark = pytest.mark.unit

SERVER = (
    "OmniNode could not sign you in just now. Wait a minute, then run onex login again."
)
CANCELLED = (
    "The sign-in was cancelled. Nothing was stored. Run onex login to try again."
)
INTERNAL = (
    "HTTP",
    "dev ",
    "sign-in.test",
    "https://",
    "http://",
    "access_denied",
    "Traceback",
)


@pytest.mark.parametrize(
    "where", [".well-known", "/token"], ids=["discovery", "token-step"]
)
@pytest.mark.parametrize("status", [500, 503])
def test_a_server_error_says_wait_a_minute_and_names_no_internals(
    where: str,
    status: int,
    home: Path,  # noqa: F811
    realm: FakeRealm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _browser(monkeypatch, realm)
    real = realm._handle

    def outage(request: httpx.Request) -> httpx.Response:
        if where in request.url.path:
            return httpx.Response(status, text="<html>unavailable</html>")
        return real(request)

    monkeypatch.setattr(realm, "_handle", outage)
    result = CliRunner().invoke(login_command, ["--timeout", "5"])
    assert result.exit_code == 1
    assert SERVER in result.output, result.output
    for internal in INTERNAL:
        assert internal not in result.output, (internal, result.output)
    assert not (home / ".onex" / "credentials.json").exists()


def test_cancelling_in_the_browser_says_so_plainly(
    home: Path,  # noqa: F811
    realm: FakeRealm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _browser(monkeypatch, realm, error="access_denied")
    result = CliRunner().invoke(login_command, ["--timeout", "5"])
    assert result.exit_code == 1
    assert CANCELLED in result.output, result.output
    for internal in INTERNAL:
        assert internal not in result.output, (internal, result.output)
    assert not (home / ".onex" / "credentials.json").exists()


def test_control_a_refused_code_still_names_its_refusal(
    home: Path,  # noqa: F811
    realm: FakeRealm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 4xx refusal is not a server error: its words are kept."""
    _browser(monkeypatch, realm, code="refused-code")
    result = CliRunner().invoke(login_command, ["--timeout", "5"])
    assert result.exit_code == 1
    assert SERVER not in result.output
    assert "refused the sign-in" in result.output, result.output
