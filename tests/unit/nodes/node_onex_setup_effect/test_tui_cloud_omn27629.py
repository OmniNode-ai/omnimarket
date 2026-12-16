# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC6, AC7, AC3: cloud work from the onex TUI.

Failures these catch: shift+tab not reaching the prompt's mode, or stealing a
form's previous-field key; a cloud task run locally or with the wrong command; the
task type not sent; the answer, receipt or dashboard link missing; a gateway's or
provider's words shown to the person; the store's error code shown instead of the
plain sign-in line; the DEV badge on prod or missing off prod; Local mode changing
the status bar.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_failure_line,
    next_task_type,
    recent_cloud_runs,
    runs_today,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import CloudSetupScreen
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _DELEGATED,
    _app,
    _commands,
    _log_text,
    _Runner,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _ready,
)

pytestmark = pytest.mark.unit

_ANSWER = "The cloud answered in three lines."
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


@pytest.fixture(autouse=True)
def _dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
    # Cloud needs the DEV sign-in and a DEV key (YES OMN27629-CLOUD-SIGNIN-EDGES);
    # the edge cases themselves are in test_tui_cloud_sign_in_omn27629.py.
    _ready(tmp_path)


async def _send(pilot: object, text: str) -> None:
    for key in text:
        await pilot.press(key)  # type: ignore[attr-defined]
    await pilot.press("enter")  # type: ignore[attr-defined]
    await pilot.pause()  # type: ignore[attr-defined]


def _status_line(app: object) -> str:
    return str(app.query_one("#status").render())  # type: ignore[attr-defined]


async def test_tui_cloud_switch_and_panel_shift_tab_sends_the_task_to_the_cloud() -> (
    None
):
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        assert _status_line(app).startswith("Local")  # always says where
        await pilot.press("shift+tab")
        await pilot.pause()
        assert _status_line(app).startswith("Cloud (DEV) · summarization")
        await _send(pilot, "hello")
        calls = [c for c in _commands(runner) if c[:2] == ("cloud", "delegate")]
        assert len(calls) == 1, _commands(runner)
        argv = calls[0]
        assert argv[2] == "hello"
        assert argv[argv.index("--task-type") + 1] == "summarization"
        assert "--json" in argv
        assert argv[argv.index("--output-dir") + 1].endswith(".onex/cloud-runs")
        assert ("delegate", "hello", "--json") not in _commands(runner)
        text = _log_text(app)
        assert _ANSWER in text
        assert "Done  ·  Cloud (DEV)" in text
        assert "run 7f3c9a11" in text
        assert "qwen3-coder" in text
        assert "412" in text
        assert "Open on dashboard: https://dev.dash.omninode.ai" in text


async def test_tui_cloud_switch_and_panel_shift_tab_back_runs_locally() -> None:
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await pilot.press("shift+tab")
        await pilot.pause()
        assert _status_line(app).startswith("Local")
        assert "Cloud" not in _status_line(app)
        await _send(pilot, "hi")
        assert ("delegate", "hi", "--json") in _commands(runner)
        assert not [c for c in _commands(runner) if c[:2] == ("cloud", "delegate")]


async def test_tui_cloud_switch_and_panel_ctrl_t_changes_the_task_type() -> None:
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        first = app._cloud_type
        await pilot.press("ctrl+t")
        await pilot.pause()
        second = app._cloud_type
        assert second == next_task_type(first, app._cloud_types)
        if len(app._cloud_types) > 1:
            assert second != first
        assert f"· {second}" in _status_line(app)
        await _send(pilot, "go")
        argv = next(c for c in _commands(runner) if c[:2] == ("cloud", "delegate"))
        assert argv[argv.index("--task-type") + 1] == second


async def test_cloud_error_lines_plain_in_the_tui_point_to_settings_not_a_command() -> (
    None
):
    said = (
        "Cloud work needs sign-in to DEV. No machine credential and no API key: "
        "either run 'onex auth login' (or: onex --dev cloud login --api-key-stdin), "
        "or set $ONEX_API_KEY to an onxk_ API key."
    )
    runner = _Runner(
        [], code=1, captured="", errors=f"[DEV] onex is using dev.\nError: {said}\n"
    )
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = _log_text(app)
        assert "Cloud isn't set up on this computer yet." in text
        assert "paste an API key from your OmniNode dashboard" in text
        assert "Open /settings, choose Set up cloud, and paste an API key" in text
        for command in ("onex auth login", "cloud login", "ONEX_API_KEY", "Error:"):
            assert command not in text, command


async def test_cloud_error_lines_plain_in_the_tui_gateway_words_never_shown() -> None:
    runner = _Runner(
        [],
        code=1,
        captured="",
        errors="Error: upstream provider said: rate limit 429 at node x\n",
    )
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = _log_text(app)
        assert "The cloud task could not start." in text
        assert "upstream provider" not in text
        assert "429" not in text


async def test_cloud_error_lines_plain_in_the_tui_unfinished_run_names_its_receipt() -> (
    None
):
    failed = json.loads(_CLOUD) | {
        "status": "failed",
        "response": None,
        "remediation": "provider text",
    }
    runner = _Runner([], code=1, captured=json.dumps(failed) + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = _log_text(app)
        assert "The cloud task did not finish (run 7f3c9a11)." in text
        assert "provider text" not in text
        assert "/tmp/runs" not in text  # a file path is no help in the onex TUI


async def test_cloud_error_lines_plain_in_the_tui_no_team_provider_key_says_the_fix() -> (
    None
):
    """Seen on the operator's Mac 2026-12-15: the gateway refused the run because
    the team has no provider key; the onex TUI says that and where to add one."""
    failed = json.loads(_CLOUD) | {
        "status": "failed",
        "response": None,
        "remediation": "Register a provider key for this tenant and retry.",
        "failure_code": "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
    }
    runner = _Runner([], code=1, captured=json.dumps(failed) + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = " ".join(_log_text(app).split())
        assert "Your team has no model provider key on DEV yet" in text
        assert "Provider keys" in text
        for raw in ("ONEX_MARKET", "tenant", "Register a provider key", "/tmp/runs"):
            assert raw not in text


async def test_cloud_error_lines_plain_in_the_tui_rejected_provider_key_says_the_fix() -> (
    None
):
    """Seen on the operator's Mac 2026-12-15 17:19Z (run 40bb81de): the provider
    refused the team's provider key at run time, the code was empty and only the
    reason named it. The onex TUI says that and where to replace the key, not
    "send it again"; the provider's own text stays out."""
    failed = json.loads(_CLOUD) | {
        "status": "failed",
        "response": None,
        "failure_code": None,
        "failure_reason": (
            "provider_key_rejected: the provider refused the key registered for "
            "this tenant. Replace it with a valid provider key and retry."
        ),
    }
    runner = _Runner([], code=1, captured=json.dumps(failed) + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = " ".join(_log_text(app).split())
        assert "The model provider refused your team's provider key on DEV" in text
        assert "Provider keys" in text
        assert "Send it again in a moment" not in text
        for raw in ("provider_key_rejected", "tenant", "retry", "/tmp/runs"):
            assert raw not in text


async def test_cloud_error_lines_plain_in_the_tui_unknown_reason_keeps_the_receipt_line() -> (
    None
):
    """A reason the onex TUI has no words for still gets the plain receipt line."""
    failed = json.loads(_CLOUD) | {
        "status": "failed",
        "response": None,
        "failure_code": None,
        "failure_reason": "something_else: provider text",
    }
    runner = _Runner([], code=1, captured=json.dumps(failed) + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = " ".join(_log_text(app).split())
        assert "The cloud task did not finish (run 7f3c9a11)." in text
        assert "provider text" not in text


async def test_environment_badge_shown_off_prod_in_the_tui_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def header(env: str | None) -> str:
        if env:
            monkeypatch.setenv("ONEX_ENV", env)
        else:
            monkeypatch.delenv("ONEX_ENV", raising=False)
        app = _app(_Runner([]))
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            return str(app._who())

    assert (await header("dev")).startswith("DEV")
    assert (await header("staging")).startswith("STAGING")
    plain = await header(None)
    assert "DEV" not in plain
    assert "STAGING" not in plain


async def test_tui_cloud_switch_and_panel_shift_tab_in_a_form_is_previous_field() -> (
    None
):
    runner = _Runner([])
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("?")  # the keys window: a pushed screen
        await pilot.pause()
        assert len(app.screen_stack) >= 2
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app._cloud is False


def _write_run(root: Path, name: str, status: str, task_type: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(
        json.dumps({"terminal_status": status, "task_type": task_type})
    )


def test_tui_cloud_switch_and_panel_reads_the_saved_runs(tmp_path: Path) -> None:
    _write_run(tmp_path, "a", "completed", "summarization")
    _write_run(tmp_path, "b", "failed", "code_review")
    runs = recent_cloud_runs(root=tmp_path)
    assert {(r["task_type"], r["status"]) for r in runs} == {
        ("summarization", "done"),
        ("code_review", "failed"),
    }
    assert runs_today(root=tmp_path) == 2
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "run.json").write_text("not json")
    assert len(recent_cloud_runs(root=tmp_path)) == 2
    assert recent_cloud_runs(root=tmp_path / "missing") == []


def test_cloud_error_lines_plain_only_onex_own_sentences_pass() -> None:
    needs = cloud_failure_line("Error: Cloud work needs sign-in to DEV. Run: x", "DEV")
    assert needs is not None
    assert "/settings" in needs
    assert "Run:" not in needs
    other = cloud_failure_line(
        "Error: Your saved cloud sign-in is for a, not DEV. Run: y", "DEV"
    )
    assert other is not None
    assert "for DEV" in other
    assert "Run:" not in other
    assert cloud_failure_line("Error: gateway 502 from provider", "DEV") is None
    assert cloud_failure_line("", "DEV") is None


async def test_local_answers_say_local_on_their_card() -> None:
    runner = _Runner([], captured=_DELEGATED + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _send(pilot, "hi")
        await pilot.pause(0.3)
        text = _log_text(app)
        assert "Done  ·  Local" in text, text
        assert "Cloud" not in text


async def test_cloud_setup_sends_the_key_on_stdin_only() -> None:
    runner = _Runner([], captured="")
    app = _app(runner)
    async with app.run_test(size=(120, 34)) as pilot:
        saved: list[bool | None] = []
        app.push_screen(CloudSetupScreen(runner), saved.append)
        await pilot.pause()
        for key in "onxk_example":
            await pilot.press(key)
        await pilot.press("enter")
        await pilot.pause(0.3)
        login = [
            (argv, stdin)
            for argv, stdin in zip(runner.calls, runner.stdins, strict=True)
            if argv[:2] == ("cloud", "login")
        ]
        assert login == [(("cloud", "login", "--api-key-stdin"), "onxk_example")]
        assert all("onxk_example" not in part for c in _commands(runner) for part in c)
        assert saved == [True]


async def test_cloud_setup_a_refused_key_says_so_and_stays_open() -> None:
    runner = _Runner([], code=1, captured="", errors="Error: 401 from gateway x\n")
    app = _app(runner)
    async with app.run_test(size=(120, 34)) as pilot:
        app.push_screen(CloudSetupScreen(runner))
        await pilot.pause()
        for key in "onxk_bad":
            await pilot.press(key)
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, CloudSetupScreen)
        said = str(app.screen.query_one("#cs-said").render())
        assert "That key didn't work." in said
        assert "401" not in said


async def test_cloud_setup_an_empty_key_runs_nothing() -> None:
    runner = _Runner([], captured="")
    app = _app(runner)
    async with app.run_test(size=(120, 34)) as pilot:
        app.push_screen(CloudSetupScreen(runner))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert not [c for c in runner.calls if c[:2] == ("cloud", "login")]
        assert "Paste your API key first." in str(
            app.screen.query_one("#cs-said").render()
        )
