# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 cloud sign-in edge cases E1-E16 in the onex TUI (YES
OMN27629-CLOUD-SIGNIN-EDGES, 2026-12-15).

Cloud work needs both the onex sign-in for this environment and a cloud key saved
for its gateway, as GitHub Copilot CLI's /delegate and Codex cloud need their
sign-in. Every case writes the real files a person's ~/.onex holds (a sign-in
session, a gateway key, a damaged config) and drives the real TUI.

Failures these catch: shift+tab turning Cloud on for a signed-out person, or for a
key saved for another environment, or with no key; the footer saying Cloud while
cloud cannot run; a cloud task sent after the sign-in ended; Cloud left on after
sign-out or an environment switch; a rejected key leaving Cloud on or showing the
onex CLI's own command; a damaged sign-in crashing the toggle; the check needing
the network; a terminal command shown in the TUI.
"""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _commands,
    _log_text,
    _Runner,
)

pytestmark = pytest.mark.unit

_DEV_GATEWAY = "https://dev.api.omninode.ai"
_STAGING_GATEWAY = "https://staging.api.omninode.ai"
_ANSWER = "The cloud answered."
_CLOUD = json.dumps(
    {
        "workflow_id": "7f3c9a11-0000-4000-8000-000000000001",
        "status": "completed",
        "task_type": "summarization",
        "response": _ANSWER,
        "model": "qwen3-coder",
        "total_tokens": 412,
        "latency_ms": 4100,
        "run_dir": "/tmp/runs/7f3c9a11",
        "environment": "dev",
        "dashboard": "https://dev.dash.omninode.ai",
        "remediation": None,
    }
)
_SIGN_IN_FIRST = "Cloud needs you to sign in to DEV first. Type /login"
_NOT_SET_UP = "Cloud isn't set up for DEV yet. In /settings, choose Set up cloud and paste an API key."
_OTHER_ENV = "Your cloud key is for another environment."
_OFF_SIGNED_OUT = "You are not signed in to DEV, so tasks run on this computer."
_KEY_REJECTED = "DEV did not accept your cloud key."


@pytest.fixture(autouse=True)
def _dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)


def _onex(tmp_path: Path) -> Path:
    return tmp_path / ".onex"


def _sign_in(tmp_path: Path, environment: str = "dev") -> None:
    """A real sign-in session for ``environment``, as `onex login` saves it."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
        ModelSignInSession,
    )

    env = load_sign_in_environments()[1][environment]
    StoreSignInSession(onex_home=_onex(tmp_path)).save(
        ModelSignInSession(
            environment=environment,
            issuer=env.issuer,
            client_id=env.client_id,
            email="you@example.com",
            subject="s",
            token_endpoint=f"{env.issuer}/token",
            revocation_endpoint=f"{env.issuer}/revoke",
            access_token=SecretStr("a"),
            refresh_token=SecretStr("r"),
            access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )


def _sign_out(tmp_path: Path, environment: str = "dev") -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )

    StoreSignInSession(onex_home=_onex(tmp_path)).clear(environment)


def _cloud_key(tmp_path: Path, gateway: str = _DEV_GATEWAY) -> None:
    """A real saved cloud key, as `onex cloud login --api-key-stdin` saves it."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=_onex(tmp_path)).save_api_key(
        tenant_slug="team", api_key="onxk_test_0000000000000000", base_url=gateway
    )


def _ready(tmp_path: Path) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path)


def _status_line(app: object) -> str:
    return str(app.query_one("#status").render())  # type: ignore[attr-defined]


def _said(app: object) -> str:
    toasts = [str(n.message) for n in app._notifications]  # type: ignore[attr-defined]
    return _log_text(app) + "\n" + "\n".join(toasts)


def _cloud_calls(runner: _Runner) -> list[tuple[str, ...]]:
    return [c for c in _commands(runner) if c[:2] == ("cloud", "delegate")]


async def _send(pilot: object, text: str) -> None:
    for key in text:
        await pilot.press(key)  # type: ignore[attr-defined]
    await pilot.press("enter")  # type: ignore[attr-defined]
    await pilot.pause()  # type: ignore[attr-defined]


async def _toggle(pilot: object) -> None:
    await pilot.press("shift+tab")  # type: ignore[attr-defined]
    await pilot.pause()  # type: ignore[attr-defined]


def _no_terminal_command(text: str) -> None:
    for command in ("onex --dev", "onex login", "cloud login", "--api-key-stdin"):
        assert command not in text, text


async def _refused(tmp_path: Path, expected: str) -> str:
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        assert _status_line(app).startswith("Local"), _status_line(app)
        assert "Cloud" not in _status_line(app)
        said = _said(app)
        assert expected in said, said
        _no_terminal_command(said)
        await _send(pilot, "hi")
        assert not _cloud_calls(runner), _commands(runner)
        assert ("delegate", "hi", "--json") in _commands(runner)
        return said


async def test_e1_signed_out_without_a_key_stays_local_and_says_sign_in(
    tmp_path: Path,
) -> None:
    await _refused(tmp_path, _SIGN_IN_FIRST)


async def test_e2_signed_out_with_a_saved_key_stays_local_and_says_sign_in(
    tmp_path: Path,
) -> None:
    _cloud_key(tmp_path)
    await _refused(tmp_path, _SIGN_IN_FIRST)


async def test_e3_signed_in_without_a_key_says_set_up_cloud(tmp_path: Path) -> None:
    _sign_in(tmp_path)
    await _refused(tmp_path, _NOT_SET_UP)


async def test_e4_signed_in_on_prod_only_counts_as_signed_out_on_dev(
    tmp_path: Path,
) -> None:
    _sign_in(tmp_path, "prod")
    _cloud_key(tmp_path)
    await _refused(tmp_path, _SIGN_IN_FIRST)


async def test_e5_a_key_for_another_environment_is_refused_at_shift_tab(
    tmp_path: Path,
) -> None:
    _sign_in(tmp_path)
    _cloud_key(tmp_path, _STAGING_GATEWAY)
    await _refused(tmp_path, _OTHER_ENV)


async def test_e6_signing_out_while_cloud_is_on_goes_back_to_local(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        assert _status_line(app).startswith("Cloud (DEV)")
        _sign_out(tmp_path)
        app._show_status(
            app._status.model_copy(update={"signed_in": False, "account": None})
        )
        await pilot.pause()
        assert _status_line(app).startswith("Local"), _status_line(app)
        assert _OFF_SIGNED_OUT in _said(app)


async def test_e7_sign_in_ending_before_send_sends_nothing_to_the_cloud(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        assert _status_line(app).startswith("Cloud (DEV)")
        _sign_out(tmp_path)  # no status read in between
        await _send(pilot, "go")
        assert not _cloud_calls(runner), _commands(runner)
        assert _SIGN_IN_FIRST in _said(app)
        assert _status_line(app).startswith("Local"), _status_line(app)


async def test_e8_signing_in_inside_the_tui_lets_cloud_on_without_a_restart(
    tmp_path: Path,
) -> None:
    _cloud_key(tmp_path)
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        assert _status_line(app).startswith("Local")
        _sign_in(tmp_path)  # what /login leaves behind
        await _toggle(pilot)
        assert _status_line(app).startswith("Cloud (DEV)"), _status_line(app)
        await _send(pilot, "now")
        assert len(_cloud_calls(runner)) == 1


async def test_e9_continue_without_signing_in_is_offered_login(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.cli import choose_local_only

    choose_local_only()
    _cloud_key(tmp_path)
    said = await _refused(tmp_path, _SIGN_IN_FIRST)
    assert "/login" in said


async def test_e10_a_damaged_sign_in_file_counts_as_signed_out_and_never_crashes(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)
    (_onex(tmp_path) / "config.yaml").write_text("sign_in: [not: a, mapping\n")
    await _refused(tmp_path, "Cloud needs you to sign in to ")


async def test_e11_switching_environment_with_cloud_on_checks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(tmp_path)  # ready on DEV, nothing on STAGING
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        assert _status_line(app).startswith("Cloud (DEV)")
        monkeypatch.setenv("ONEX_ENV", "staging")
        app._show_status(app._status)
        await pilot.pause()
        assert _status_line(app).startswith("Local"), _status_line(app)
        assert "STAGING" in _said(app)


async def test_e12_onex_always_starts_local_even_when_cloud_is_ready(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)
    app = _app(_Runner([], captured=_CLOUD + "\n"))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert _status_line(app).startswith("Local")


async def test_e14_a_cloud_task_that_outlives_the_sign_in_shows_its_answer(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)

    class _SignsOutMidRun(_Runner):
        async def capture(self, argv, stdin=None):  # type: ignore[no-untyped-def]
            if argv[:2] == ("cloud", "delegate"):
                _sign_out(tmp_path)
            return await super().capture(argv, stdin)

    runner = _SignsOutMidRun([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        await _send(pilot, "long task")
        for _ in range(4):
            await pilot.pause()
        assert _ANSWER in _log_text(app)
        assert _status_line(app).startswith("Local"), _status_line(app)
        assert _OFF_SIGNED_OUT in _said(app)
        await _send(pilot, "next")
        assert len(_cloud_calls(runner)) == 1
        assert ("delegate", "next", "--json") in _commands(runner)


async def test_e15_a_rejected_key_says_so_in_plain_words_and_goes_local(
    tmp_path: Path,
) -> None:
    _ready(tmp_path)
    err = (
        "Error: the gateway rejected the API key (401) when asked to submit the "
        "delegation. A key is valid only at the gateway that minted it, and this "
        "call went to https://dev.api.omninode.ai; the key may also be revoked or "
        "truncated on paste. To replace it, run onex cloud login --api-key-stdin.\n"
    )
    runner = _Runner([], code=1, captured="", errors=err)
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _toggle(pilot)
        await _send(pilot, "go")
        for _ in range(3):
            await pilot.pause()
        said = _said(app)
        assert _KEY_REJECTED in said, said
        _no_terminal_command(said)
        assert "401" not in said
        assert _status_line(app).startswith("Local"), _status_line(app)


async def test_e16_the_check_needs_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready(tmp_path)

    def _offline(*_a: object, **_k: object) -> None:
        raise OSError("offline")

    app = _app(_Runner([], captured=_CLOUD + "\n"))
    async with app.run_test(size=(140, 40)) as pilot:
        monkeypatch.setattr(socket, "create_connection", _offline)
        monkeypatch.setattr(socket.socket, "connect", _offline)
        await _toggle(pilot)
        assert _status_line(app).startswith("Cloud (DEV)"), _status_line(app)
