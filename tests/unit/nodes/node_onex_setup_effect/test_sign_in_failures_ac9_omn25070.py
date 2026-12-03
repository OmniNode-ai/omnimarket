# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC9: the sign-in failures an independent review of #7229 found.

The settings cases run the real sign-in node against a throwaway home and a
closed local port; only ``onex`` subprocesses are replaced.

Failure modes:
  F1  a switch whose HTTP client cannot be built closes the app with a traceback.
  F2  a switch whose server cannot revoke shows the node's raw reason: the
      exception name and the server's address.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, Static

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type

pytestmark = pytest.mark.unit

#: Nothing listens here, so the sign-in server is unreachable.
ISSUER = "http://127.0.0.1:9/realms/ac9"
EMAIL = "person@example.test"


def _store_session(home: Path, environment: str) -> None:
    StoreSignInSession(onex_home=home / ".onex").save(
        ModelSignInSession(
            environment=environment,
            issuer=ISSUER,
            client_id="onex-cli",
            email=EMAIL,
            name=None,
            subject="subject",
            token_endpoint=f"{ISSUER}/token",
            revocation_endpoint=f"{ISSUER}/revoke",
            access_token=SecretStr("access-value"),
            refresh_token=SecretStr("refresh-value"),
            access_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home signed in to ``dev``, with ``staging`` to switch to."""
    for name in [n for n in os.environ if n.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    folder = tmp_path / "home"
    (folder / ".onex").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _: folder))
    environments = tmp_path / "environments.yaml"
    row = {
        "issuer": ISSUER,
        "client_id": "onex-cli",
        "dashboard": "http://127.0.0.1:9/dashboard",
        "gateway": "http://127.0.0.1:9/gateway",
    }
    environments.write_text(
        yaml.safe_dump(
            {
                "default_environment": "dev",
                "environments": {"dev": row, "staging": row},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "launches")
    monkeypatch.setattr(cli_tui.ThemeStore, "_path", tmp_path / "theme")
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda *_: {})
    monkeypatch.setattr(cli_tui.OnexTui, "_who", lambda _: Text(""))
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: True)
    _store_session(folder, "dev")
    return folder


async def _switch_to_staging(pilot: Pilot[int], app: cli_tui.OnexTui) -> None:
    await sup.settle(pilot)
    await _type(pilot, "/settings")
    await pilot.press("enter")
    await sup.settle(pilot, 30)
    app.screen.query_one("#env-staging", Button).press()
    await sup.settle(pilot, 10)
    await app.workers.wait_for_complete()
    await sup.settle(pilot, 30)


def _settings_note(app: cli_tui.OnexTui) -> str:
    screen = next(s for s in app.screen_stack if isinstance(s, cli_tui.SettingsScreen))
    return str(screen.query_one("#snote", Static).render())


# F1
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_switch_that_cannot_build_its_client_keeps_the_app_open(
    size: tuple[int, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # httpx refuses this scheme with a ValueError while the client is built.
    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:1080")
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await _switch_to_staging(pilot, app)
        assert isinstance(app.screen, cli_tui.SettingsScreen)
        assert "The environment could not be changed" in _settings_note(app)
        text = sup.screen_text(app)
        assert "socks" not in text, text
        assert "ValueError" not in text, text


# F2
@pytest.mark.parametrize("size", sup.SIZES)
async def test_an_unconfirmed_sign_out_is_said_in_plain_words(
    size: tuple[int, int], home: Path
) -> None:
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await _switch_to_staging(pilot, app)
        # The sign-in screen covers Settings until staging is signed in to.
        _store_session(home, "staging")
        app.sync_gate()
        await sup.settle(pilot, 30)
        assert isinstance(app.screen, cli_tui.SettingsScreen)
        note = " ".join(_settings_note(app).split())
        text = sup.screen_text(app)
        for raw in ("ConnectError", "realms", "cannot reach"):
            assert raw not in note, note
            assert raw not in text, text
        assert f"Signed out of dev ({EMAIL}) first." in note
        assert "The sign-in server did not confirm the sign-out" in note
        assert "Check your connection" in note
