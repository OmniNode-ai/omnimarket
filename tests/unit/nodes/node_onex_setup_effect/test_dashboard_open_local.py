# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Dashboard tab's Open opens the LOCAL dashboard with its own session.

Failure modes: the local panel runs the hosted `dashboard open` (which needs the
gateway sign-in and so refuses a local-only customer); the local verb prints or
logs the session token; the local verb opens a dashboard that is not running.
"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_dashboard as cd
from omnimarket.nodes.node_onex_setup_effect.cli_tui import DashboardScreen
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_setup_dashboard
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_dashboard import (
    _app,
    _Dashboard,
    _open_dashboard,
    _settle,
)

pytestmark = pytest.mark.unit

_URL = "http://127.0.0.1:59008"
_SESSION = "planted-local-session-9d2e"


class _Store:
    async def get_secret(self, key: str) -> str | None:
        return _SESSION if key == "setup.dashboard.session" else None


def _owner(running: bool) -> type:
    class _Owner:
        def observe(self, plan: object) -> ModelSetupObservation:
            if not running:
                return ModelSetupObservation(
                    step="dashboard", status="unavailable", fix="start it"
                )
            return ModelSetupObservation(
                step="dashboard",
                status="success",
                evidence={
                    "url": _URL,
                    "pid": "55016",
                    "credential_ref": "setup.dashboard.session",
                },
            )

    return _Owner


def _no_gateway_sign_in(monkeypatch: pytest.MonkeyPatch, tmp_path: object) -> None:
    monkeypatch.setattr(cd, "_onex_root", lambda: tmp_path)  # holds no credential


def test_open_local_opens_the_local_url_with_its_session_and_needs_no_sign_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    _no_gateway_sign_in(monkeypatch, tmp_path)
    monkeypatch.setattr(handler_setup_dashboard, "HandlerSetupDashboard", _owner(True))
    monkeypatch.setattr(cd, "LocalByokCredentialStore", _Store)
    launched: list[str] = []
    monkeypatch.setattr(cd.click, "launch", lambda url: launched.append(url) or 0)

    result = CliRunner().invoke(cd.dashboard_open_local, ["--json"])

    assert result.exit_code == 0, result.output
    assert launched == [f"{_URL}/?token={_SESSION}"]
    document = json.loads(result.output)
    assert document["status"] == "success"
    assert _SESSION not in result.output


def test_open_local_refuses_when_the_dashboard_is_not_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    _no_gateway_sign_in(monkeypatch, tmp_path)
    monkeypatch.setattr(handler_setup_dashboard, "HandlerSetupDashboard", _owner(False))
    monkeypatch.setattr(cd, "LocalByokCredentialStore", _Store)
    launched: list[str] = []
    monkeypatch.setattr(cd.click, "launch", lambda url: launched.append(url) or 0)

    result = CliRunner().invoke(cd.dashboard_open_local, ["--json"])

    assert result.exit_code == 1
    assert launched == []
    assert json.loads(result.output)["status"] == "unavailable"


def test_the_hosted_open_still_needs_the_gateway_sign_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """Positive control: the hosted verb is unchanged and refuses without sign-in."""
    _no_gateway_sign_in(monkeypatch, tmp_path)
    result = CliRunner().invoke(cd.dashboard_open, ["--json"])
    assert result.exit_code != 0
    assert "not signed in" in result.output


async def test_the_local_panel_open_runs_the_local_action_not_the_hosted_one() -> None:
    runner = _Dashboard(running=True)
    app = _app(runner)
    async with app.run_test(size=(160, 44)) as pilot:
        await _open_dashboard(pilot)
        assert isinstance(app.screen, DashboardScreen)
        await pilot.press("enter")
        await _settle(pilot, 16)
    assert ("dashboard", "open-local", "--json") in runner.calls
    assert ("dashboard", "open", "--json") not in runner.calls
