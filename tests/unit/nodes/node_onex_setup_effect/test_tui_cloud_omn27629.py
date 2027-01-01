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
from textual.pilot import Pilot

from omnimarket.handlers.routing.customer_key_terminus import (
    EnumCustomerKeyRefusalReason,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_failure_line,
    next_task_type,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import CloudSetupScreen, OnexTui
from tests.unit.cli.test_cloud_failure_causes_omn27629 import (
    KEY_SENTENCES,
    OWN_SERVER,
    RAW_TEXT,
    SENTENCES,
    UNKNOWN_CAUSE,
    expected,
    key_refusal,
)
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
        "model": "cloud-model-q",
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


async def _send(pilot: Pilot[None], text: str) -> None:
    for key in text:
        await pilot.press(key)
    await pilot.press("enter")
    await pilot.pause()


def _status_line(app: OnexTui) -> str:
    return str(app.query_one("#status").render())


async def test_tui_cloud_switch_and_panel_shift_tab_sends_the_task_to_the_cloud() -> (
    None
):
    runner = _Runner([], captured=_CLOUD + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        assert _status_line(app).startswith("Local")  # always says where
        await pilot.press("shift+tab")
        await pilot.pause()
        assert _status_line(app).startswith("Cloud (DEV) · Auto")
        await _send(pilot, "hello")
        calls = [c for c in _commands(runner) if c[:2] == ("cloud", "delegate")]
        assert len(calls) == 1, _commands(runner)
        argv = calls[0]
        assert argv[2] == "hello"
        assert "--task-type" not in argv
        assert "--json" in argv
        assert argv[argv.index("--output-dir") + 1].endswith(".onex/cloud-runs")
        assert ("delegate", "hello", "--json") not in _commands(runner)
        text = _log_text(app)
        assert _ANSWER in text
        # Amended 2026-12-24 (OMN-26620 AC218): the words say where the text went.
        assert "Done  ·  sent to OmniNode Cloud (DEV)" in text
        assert "run 7f3c9a11" in text
        assert "cloud-model-q" in text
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
        "DEV needs a cloud key: run onex --dev cloud login --api-key-stdin "
        "and paste one from https://dev.app.omninode.ai/app/api-keys."
    )
    runner = _Runner(
        [], code=1, captured="", errors=f"[DEV] onex is using dev.\nError: {said}\n"
    )
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        text = _log_text(app)
        assert "Cloud needs an API key: choose Set up cloud in /settings" in text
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
        text = " ".join(_log_text(app).split())
        assert UNKNOWN_CAUSE.format(run="7f3c9a11") in text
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
        assert "onex does not know why" not in text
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
        assert UNKNOWN_CAUSE.format(run="7f3c9a11") in text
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


def test_cloud_error_lines_plain_only_onex_own_sentences_pass() -> None:
    needs = cloud_failure_line(
        "Error: DEV needs a cloud key: run x and paste one.", "DEV"
    )
    assert needs is not None
    assert "/settings" in needs
    assert "run onex" not in needs
    other = cloud_failure_line(
        "Error: Your saved cloud key is for a, not DEV: run y and paste one.", "DEV"
    )
    assert other is not None
    assert "for DEV" in other
    assert "run onex" not in other
    assert cloud_failure_line("Error: gateway 502 from provider", "DEV") is None
    assert cloud_failure_line("", "DEV") is None


async def test_local_answers_say_local_on_their_card() -> None:
    # Amended 2026-12-24 (OMN-26620 AC218): the words say where the text went.
    answered = json.loads(_DELEGATED)
    answered["result"]["attempts"] = [{"host": "127.0.0.1"}]
    runner = _Runner([], captured=json.dumps(answered) + "\n")
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await _send(pilot, "hi")
        await pilot.pause(0.3)
        text = _log_text(app)
        assert "Done  ·  on this computer" in text, text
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


async def test_cloud_setup_a_refused_key_says_so_and_stays_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    monkeypatch.delenv("ONEX_ENVIRONMENTS_FILE", raising=False)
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
        said = " ".join(str(app.screen.query_one("#cs-said").render()).split())
        assert "That key didn't work" in said
        assert "401" not in said
        # keys are made on the page that the window's first line names, not on the dashboard
        about = str(app.screen.query_one("#cs-about").render())
        assert "https://dev.app.omninode.ai/app/api-keys" in about
        assert "check it on the page named above" in said
        assert "dashboard" not in said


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


@pytest.mark.parametrize("choose", [False, True], ids=["ac42-auto", "ac40-ctrl-t"])
async def test_cloud_autotype_pilot(tmp_path: Path, choose: bool) -> None:
    from click.testing import CliRunner

    from omnimarket.cli.cli_cloud import _public_task_classes, cloud_group
    from tests.unit.cli.test_cli_cloud import _factory

    factory, made = _factory()
    receipts: list[dict[str, object]] = []

    class CloudRunner(_Runner):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] != ("cloud", "delegate"):
                return await super().capture(argv, stdin)
            self.calls.append(argv)
            result = CliRunner().invoke(
                cloud_group,
                [*argv[1:], "--onex-home", str(tmp_path / ".onex")],
                obj={"transport_factory": factory},
            )
            if result.exit_code == 0:
                receipts.append(json.loads(result.stdout))
            return result.exit_code, result.stdout, result.stderr

    runner = CloudRunner([])
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        if choose:
            await pilot.press("ctrl+t")
        else:
            assert _status_line(app).startswith("Cloud (DEV) · Auto")
        await _send(pilot, "write a function to add two numbers")
        expected = "summarization" if choose else "code_generation"
        assert len(made) == 1
        assert made[0].submitted is not None
        assert made[0].submitted["task_type"] == expected
        assert receipts[0]["task_type_resolution"] == ("chosen" if choose else "picked")
        argv = next(c for c in runner.calls if c[:2] == ("cloud", "delegate"))
        if choose:
            assert argv[argv.index("--task-type") + 1] == expected
        else:
            assert "--task-type" not in argv
            assert "code_generation (picked)" in _status_line(app)
            public = _public_task_classes()
            for name in ["summarization", *sorted(public - {"summarization"}), "Auto"]:
                await pilot.press("ctrl+t")
                assert _status_line(app).startswith(f"Cloud (DEV) · {name}")


async def test_cloud_autotype_ac42_shows_receipt_without_changing_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
        _cloud_key,
        _sign_in,
    )

    monkeypatch.delenv("ONEX_ENV")
    _sign_in(tmp_path, "prod")
    _cloud_key(tmp_path, load_sign_in_environments()[1]["prod"].gateway)
    receipt = json.loads(_CLOUD) | {
        "task_type": "research",
        "task_type_resolution": "picked",
    }
    runner = _Runner([], captured=json.dumps(receipt))
    app = _app(runner)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("shift+tab")
        assert _status_line(app).startswith("Cloud · Auto")
        await _send(pilot, "hello")
        assert _status_line(app).startswith("Cloud · research (picked)")
        await _send(pilot, "again")
        calls = [a for a in runner.calls if a[:2] == ("cloud", "delegate")]
        assert len(calls) == 2
        assert all("--task-type" not in a for a in calls)


async def test_cloud_autotype_ac42_ctrl_t_in_local_leaves_cloud_on_auto() -> None:
    """ctrl+t in Local mode changes nothing and says how to reach the cloud type."""
    app = _app(_Runner([]))
    async with app.run_test(size=(80, 24)) as pilot:
        assert _status_line(app).startswith("Local")
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert _status_line(app).startswith("Local")
        said = [str(n.message) for n in app._notifications]
        assert "Cloud task type:" not in " ".join(said)
        assert any("shift+tab" in s for s in said), said
        await pilot.press("shift+tab")
        assert _status_line(app).startswith("Cloud (DEV) · Auto")


# --- Amendment 13 A2 (AC7): a gateway that does not answer, in the TUI ---
#
# Failures these catch: "could not start" for a task that may be running; the same words for
# three different cases; a terminal command in the TUI; Cloud turned off by an outage.

_NO_ANSWERS = [
    (
        "DEV did not answer: check your internet connection, then try again.",
        "DEV did not answer: check your internet connection, then try again.",
    ),
    (
        "DEV gave no clear answer, so your task may have started: look at your dashboard "
        "before you send it again.",
        "DEV gave no clear answer, so your task may have started: look at your dashboard "
        "before you send it again.",
    ),
    (
        "DEV stopped answering, but your task may still finish: get it later with "
        "onex --dev cloud receipt 7f3c9a11-0000-4000-8000-000000000001.",
        "DEV stopped answering, but your task may still finish: look for it on your "
        "dashboard before you send it again.",
    ),
    # Amendment 24: the gateway said that the task ended, and its result did not come
    pytest.param(
        "Your task has ended, but DEV did not send its result: get it later with "
        "onex --dev cloud receipt 7f3c9a11-0000-4000-8000-000000000001.",
        "Your task has ended, but DEV did not send its result: look for it on your "
        "dashboard.",
        id="ended_task",
    ),
    pytest.param(
        "Your task has ended, but the gateway at the address you typed (not shown) did "
        "not send its result: get it later with onex --dev cloud receipt "
        "7f3c9a11-0000-4000-8000-000000000001 --api-key-file key, and add the same "
        "--base-url.",
        "Your task has ended, but DEV did not send its result: look for it on your "
        "dashboard.",
        id="ended_task_typed_address",
    ),
]


@pytest.mark.parametrize(("cli_line", "tui_line"), _NO_ANSWERS)
async def test_cloud_error_lines_plain_the_tui_says_what_is_known(
    cli_line: str, tui_line: str
) -> None:
    errors = f"submitted delegation 7f3c9a11\nError: {cli_line}\n"
    app = _app(_Runner([], code=1, captured="", errors=errors))
    async with app.run_test(size=(200, 40)) as pilot:
        await pilot.press("shift+tab")
        await pilot.pause()
        await _send(pilot, "hello")
        for _ in range(3):
            await pilot.pause()
        shown = " ".join(_log_text(app).split())
        assert tui_line in shown, shown
        assert "onex --dev" not in shown
        assert "cloud receipt" not in shown
        assert "could not start" not in shown
        assert _status_line(app).startswith("Cloud (DEV)")  # an outage is not a refusal


@pytest.mark.parametrize(
    "words",
    [
        "gateway 502 from provider",
        "the gateway did not answer",
        "the model stopped answering after 40 tokens",
        "[ONEX_CORE_090_NETWORK_ERROR] could not reach the OmniNode gateway",
    ],
)
def test_cloud_error_lines_plain_other_words_are_not_taken_for_an_outage(
    words: str,
) -> None:
    assert cloud_failure_line(f"Error: {words}", "DEV") is None


# --- Amendments 14 and 16 (AC7): a cloud task that failed says why, in the TUI ---
#
# The failure list and the sentences are in tests/unit/cli/test_cloud_failure_causes_omn27629.py.


def _failed_run(**fields: object) -> str:
    failed = json.loads(_CLOUD) | {
        "status": "failed",
        "response": None,
        "remediation": RAW_TEXT,
        "failure_code": "ONEX_DELEGATION_PROVIDER_ERROR",
        "failure_reason": f"something_else: {RAW_TEXT}",
        "failure_cause": None,
    }
    return json.dumps(failed | fields) + "\n"


async def _tui_says(document: str) -> tuple[str, str]:
    """What the onex TUI shows for a failed cloud run, and its status line."""
    app = _app(_Runner([], code=1, captured=document))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await _send(pilot, "hello")
        return " ".join(_log_text(app).split()), _status_line(app)


def _assert_nothing_raw(said: str, *more: str) -> None:
    for raw in ("SYNTHETIC", "something_else", "ONEX_", " --", "/tmp/runs", *more):
        assert raw not in said


@pytest.mark.parametrize("cause", sorted(SENTENCES))
async def test_cloud_failure_cause_in_the_tui(cause: str) -> None:
    said, status = await _tui_says(_failed_run(failure_cause=cause))
    assert expected(cause, "DEV", "7f3c9a11") in said
    _assert_nothing_raw(said, cause)
    assert status.startswith("Cloud")  # only a refused provider key turns Cloud off


@pytest.mark.parametrize("cause", sorted(KEY_SENTENCES))
async def test_cloud_failure_cause_in_the_tui_the_provider_key(cause: str) -> None:
    said, status = await _tui_says(_failed_run(failure_cause=cause))
    assert KEY_SENTENCES[cause].format(where="DEV") in said
    assert "send the task again. (run 7f3c9a11)" in said
    _assert_nothing_raw(said, cause)
    assert status.startswith("Local" if cause == "provider_auth_failed" else "Cloud")


@pytest.mark.parametrize("cause", ["unknown", "a_cause_of_tomorrow", "", 7, [], None])
async def test_cloud_failure_cause_the_tui_does_not_know(cause: object) -> None:
    said, status = await _tui_says(_failed_run(failure_cause=cause))
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    _assert_nothing_raw(said, "a_cause_of_tomorrow")
    assert status.startswith("Cloud")


async def test_cloud_failure_cause_the_tui_uses_the_answer_of_the_cli() -> None:
    """The CLI knows whose key it was; the reason alone would blame the team's."""
    said, _ = await _tui_says(
        _failed_run(
            failure_cause="unknown", failure_reason="PROVIDER_BILLING (HTTP 402)"
        )
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said


async def test_cloud_failure_cause_of_a_finished_run_without_an_answer() -> None:
    said, _ = await _tui_says(
        _failed_run(status="completed", failure_code=None, failure_reason=None)
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said


@pytest.mark.parametrize(
    "told",
    [
        {"failure_reason": "PROVIDER_BILLING (HTTP 402)"},
        {"failure_reason": "PROVIDER_MODEL_NOT_FOUND (HTTP 404)"},
        {"failure_code": "ONEX_DELEGATION_PROVIDER_QUOTA_EXHAUSTED"},
    ],
)
async def test_cloud_failure_cause_in_the_tui_an_older_onex_blames_nobody(
    told: dict[str, str],
) -> None:
    said, status = await _tui_says(_failed_run(**told))
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert status.startswith("Cloud")


@pytest.mark.parametrize(
    ("cause", "line"),
    [
        ("timeout", SENTENCES["timeout"]),
        ("unknown", UNKNOWN_CAUSE.replace(" (run {run})", "")),
    ],
)
async def test_cloud_failure_cause_in_the_tui_without_a_run(
    cause: str, line: str
) -> None:
    said, _ = await _tui_says(_failed_run(workflow_id=None, failure_cause=cause))
    assert line in said
    assert "(run" not in said


@pytest.mark.parametrize(
    "reason",
    [
        EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH,
        EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH,
    ],
)
async def test_cloud_failure_cause_in_the_tui_a_task_omninode_refused(
    reason: EnumCustomerKeyRefusalReason,
) -> None:
    said, status = await _tui_says(
        _failed_run(
            failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
            failure_reason=key_refusal(reason)["failure_reason"],
        )
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert "provider key" not in said
    assert status.startswith("Cloud")


async def test_cloud_failure_cause_in_the_tui_your_own_server_without_an_answer() -> (
    None
):
    """The CLI gave no cause, so the TUI finds it from the code and the reason."""
    refused = key_refusal(EnumCustomerKeyRefusalReason.ADDRESS_NOT_PUBLIC)
    said, status = await _tui_says(
        _failed_run(
            failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
            failure_reason=refused["failure_reason"],
        )
    )
    assert expected(OWN_SERVER, "DEV", "7f3c9a11") in said
    assert "provider key" not in said
    assert status.startswith("Cloud")


async def test_cloud_failure_cause_in_the_tui_names_no_text_above() -> None:
    """The TUI does not show the draft of a failed run, so no line may point at it."""
    said, _ = await _tui_says(
        _failed_run(failure_cause="timeout", response="SYNTHETIC_DRAFT")
    )
    assert SENTENCES["timeout"] in said
    assert "SYNTHETIC_DRAFT" not in said


@pytest.mark.parametrize("cause", ["a_cause_of_tomorrow", 7, ["timeout"]])
async def test_cloud_failure_cause_in_the_tui_a_newer_onex_is_not_guessed(
    cause: object,
) -> None:
    said, status = await _tui_says(
        _failed_run(
            failure_cause=cause,
            failure_reason="provider_key_rejected: the provider refused the key",
        )
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert status.startswith("Cloud")
