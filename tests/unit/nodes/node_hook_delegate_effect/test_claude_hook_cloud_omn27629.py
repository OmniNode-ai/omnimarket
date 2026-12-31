# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Claude Code prompts go to onex cloud when Cloud is saved on (OMN-27629,
YES OMN27629-CLAUDE-CLOUD, 2026-12-15).

Seen 2026-12-15 17:36Z: Cloud on in the onex TUI, yet a Claude Code prompt ran
on this computer, because the onex TUI's switch lived only in its window and
the hook never asked. Failure modes, one test or more each:
  C1  Cloud saved on but not signed in, no key, or a key for another
      environment: the prompt is sent to the cloud anyway, or runs locally
      without a line saying why.
  C2  the environment is ignored: a choice saved for STAGING sends DEV work.
  C3  a prompt whose task type the cloud does not take is sent anyway. Since
      2026-12-19 the hook sends no task type and `onex cloud delegate` picks
      one the cloud takes (P1-P3 below).
  C4  a cloud run that does not finish in time also runs locally (paid twice),
      or says nothing.
  C5  a rejected key (provider or gateway) leaves Cloud on, or says nothing.
  C6  the saved choice is read once and goes stale.
  C7  an @claude prompt is sent anywhere.
  C8  the answer does not say it came from the cloud, and where.
  C9  with Cloud off (the default) anything changes.
  S1  shift+tab in the onex TUI is not saved; a new onex TUI forgets it.
  S2  `onex delegation cloud on|off` does not save, or turns Cloud on when
      it cannot run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.routing.customer_key_terminus import (
    EnumCustomerKeyRefusalReason,
)
from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.projection import sqlite_database
from tests.unit.cli.test_cloud_failure_causes_omn27629 import (
    KEY_SENTENCES,
    OWN_SERVER,
    RAW_TEXT,
    SENTENCES,
    UNKNOWN_CAUSE,
    expected,
    key_refusal,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _STAGING_GATEWAY,
    _cloud_key,
    _sign_in,
    _sign_out,
)
from tests.unit.nodes.node_onex_setup_effect.tui_parts import tasks_begin_at_once

__all__ = ["tasks_begin_at_once"]

pytestmark = pytest.mark.unit

_PROMPT = (
    "Explain this text: a mutex has a single owner, while a semaphore only"
    " counts available permits."
)
_LOCAL_ANSWER = "Answered on this computer."
_CLOUD_ANSWER = "Answered in the cloud."
_RUN = "7f3c9a11-0000-4000-8000-000000000001"


def _cloud_doc(**fields: object) -> str:
    return json.dumps(
        {
            "workflow_id": _RUN,
            "status": "completed",
            "task_type": "summarization",
            "response": _CLOUD_ANSWER,
            "model": "cloud-model-q",
            "environment": "dev",
            "failure_code": None,
            "failure_reason": None,
        }
        | fields
    )


class _Onex:
    """Stands in for the `onex` process: `onex delegate` and `onex cloud delegate`."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.limits: list[float] = []
        self.cloud = ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=_cloud_doc()
        )

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append(args)
        self.limits.append(timeout_seconds)
        if args[:2] == ["cloud", "delegate"]:
            return self.cloud
        document = {
            "run_id": "run-local",
            "result": {"response": _LOCAL_ANSWER, "model_name": "served-model-x"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(document)
        )

    def cloud_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["cloud", "delegate"]]

    def local_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:1] == ["delegate"]]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    store = tmp_path / "evidence" / "delegation.sqlite"
    store.parent.mkdir()
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", store)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ONEX_ENV", "dev")
    for name in (
        "ONEX_HOOKS_MASK",
        "OMNIBASE_ENV_FILE",
        "OMNICLAUDE_HOOKS_DISABLED",
        "PRE_TOOL_DELEGATION_DISABLED",
        "ONEX_HOOK_DELEGATE_TIMEOUT_S",
        "ONEX_ENVIRONMENTS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return folder


@pytest.fixture
def onex(monkeypatch: pytest.MonkeyPatch) -> _Onex:
    made = _Onex()
    monkeypatch.setattr(
        HandlerDelegateCli, "run", lambda _self, args, limit: made.run(args, limit)
    )
    return made


def _ready(home: Path) -> None:
    _sign_in(home)
    _cloud_key(home)


def _cloud_saved(on: bool, environment: str = "dev") -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import save_cloud

    save_cloud(on, environment)


def _is_saved_on(environment: str = "dev") -> bool:
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import cloud_saved

    return cloud_saved(environment)


def _ask(prompt: str = _PROMPT) -> str:
    result: Result = CliRunner().invoke(
        cli_claude_hook.delegation_hook_command,
        input=json.dumps(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "session-1",
                "prompt": prompt,
            }
        ),
    )
    assert result.exit_code == 0, result.output
    if not result.stdout:
        return ""
    document = json.loads(result.stdout)
    return " ".join(str(document["hookSpecificOutput"]["additionalContext"]).split())


# C9 -------------------------------------------------------------------------


def test_c9_cloud_off_by_default_runs_on_this_computer_as_before(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    said = _ask()
    assert onex.cloud_calls() == []
    assert len(onex.local_calls()) == 1
    assert "Answered by onex with served-model-x." in said
    assert "Cloud" not in said


# C8 -------------------------------------------------------------------------


def test_c8_cloud_on_sends_the_prompt_to_the_cloud_and_says_so(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    said = _ask()
    assert onex.local_calls() == [], "paid twice: the cloud and this computer"
    (call,) = onex.cloud_calls()
    assert _PROMPT in call
    assert "--json" in call
    assert "--task-type" not in call
    assert _CLOUD_ANSWER in said
    assert "Answered by onex in the cloud (DEV) with cloud-model-q." in said
    assert _RUN in said


# C1 -------------------------------------------------------------------------


def test_c1_cloud_on_but_signed_out_runs_here_and_says_why(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _sign_out(home)
    _cloud_saved(True)
    said = _ask()
    assert onex.cloud_calls() == []
    assert len(onex.local_calls()) == 1
    assert _LOCAL_ANSWER in said
    assert "Cloud is off: you are not signed in to DEV" in said
    assert "onex --dev login" in said


def test_c1_cloud_on_with_no_cloud_key_runs_here_and_says_why(
    onex: _Onex, home: Path
) -> None:
    _sign_in(home)
    _cloud_saved(True)
    said = _ask()
    assert onex.cloud_calls() == []
    assert "Cloud is off: DEV needs a cloud key" in said
    assert "paste one from https://dev.app.omninode.ai/app/api-keys" in said
    assert _LOCAL_ANSWER in said


def test_c1_cloud_on_with_a_key_for_another_environment_runs_here(
    onex: _Onex, home: Path
) -> None:
    _sign_in(home)
    _cloud_key(home, _STAGING_GATEWAY)
    _cloud_saved(True)
    said = _ask()
    assert onex.cloud_calls() == []
    assert "Cloud is off: your saved cloud key is for another environment" in said


# C2 -------------------------------------------------------------------------


def test_c2_a_choice_saved_for_staging_does_not_send_dev_work(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True, "staging")
    said = _ask()
    assert onex.cloud_calls() == []
    assert "Cloud" not in said
    assert not _is_saved_on("dev")


# C4 -------------------------------------------------------------------------


def test_c4_a_cloud_run_out_of_time_says_so_and_does_not_run_here(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(state=EnumDelegateCliState.TIMED_OUT)
    said = _ask()
    assert onex.local_calls() == [], "paid twice"
    assert "did not finish in time" in said
    assert "@claude" in said


def test_c4_a_cloud_run_that_failed_says_its_run_and_does_not_run_here(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        stdout=_cloud_doc(
            status="failed", response=None, failure_reason="upstream: provider text"
        ),
    )
    said = _ask()
    assert onex.local_calls() == []
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert "provider text" not in said
    assert _is_saved_on()


@pytest.mark.parametrize("limit", [None, "120"])
def test_p4_a_cloud_run_of_up_to_the_delegation_limit_is_waited_for(
    onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch, limit: str | None
) -> None:
    """OMN-21261 AC9: a delegated run lasting up to the limit (240 s) is answered.

    Seen 2026-12-19: the cloud route waited 20 s less than the delegation's limit
    (220 s of 240), so a cloud run of 221-240 s was cut off. The wait is now the
    limit itself; the onex process is stopped inside the hook's own grace, so the
    hook still answers before its alarm (limit + GRACE_SECONDS) and Claude Code's.
    """
    from omnimarket.nodes.node_hook_delegate_effect.cli_claude_hook import (
        _DEFAULT_TIMEOUT_S,
        GRACE_SECONDS,
    )

    if limit is not None:
        monkeypatch.setenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", limit)
    expected = float(limit) if limit is not None else _DEFAULT_TIMEOUT_S
    _ready(home)
    _cloud_saved(True)
    _ask()
    (call,) = onex.cloud_calls()
    (cap,) = [lim for c, lim in zip(onex.calls, onex.limits, strict=True) if c is call]
    wait = int(call[call.index("--timeout") + 1])
    assert wait == int(expected), f"the cloud waits {wait} s of a {expected} s limit"
    assert cap > wait, "the onex process is stopped before its own wait ends"
    assert cap <= expected + GRACE_SECONDS - 10, (
        f"the onex process may run {cap} s, leaving the hook under 10 s to answer"
        f" before its alarm at {expected + GRACE_SECONDS} s"
    )


def test_c4_a_cloud_task_that_could_not_start_runs_here_with_a_line(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr="Error: network down"
    )
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert "Cloud could not start this task" in said
    assert "network down" not in said


# C5 -------------------------------------------------------------------------


def test_c5_a_provider_refused_key_turns_cloud_off_and_runs_here(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        stdout=_cloud_doc(
            status="failed",
            response=None,
            failure_reason=(
                "provider_key_rejected: the provider refused the key registered "
                "for this tenant. Replace it with a valid provider key and retry."
            ),
        ),
    )
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert "Cloud is now off" in said
    assert "provider key" in said
    assert "Provider keys" in said
    assert "tenant" not in said
    assert not _is_saved_on()


def test_c5_a_gateway_refused_key_turns_cloud_off_and_runs_here(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        stderr="Error: DEV did not accept your cloud key: run onex --dev cloud login --api-key-stdin and paste a new one from https://dev.app.omninode.ai/app/api-keys.",
    )
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert "Cloud is now off: DEV did not accept your cloud key" in said
    assert not _is_saved_on()


# C6 / C7 --------------------------------------------------------------------


def test_c6_the_choice_is_read_fresh_for_every_prompt(onex: _Onex, home: Path) -> None:
    _ready(home)
    _cloud_saved(True)
    _ask()
    _cloud_saved(False)
    _ask()
    assert len(onex.cloud_calls()) == 1
    assert len(onex.local_calls()) == 1


def test_c7_an_at_claude_prompt_goes_nowhere(onex: _Onex, home: Path) -> None:
    _ready(home)
    _cloud_saved(True)
    assert _ask("@claude " + _PROMPT) == ""
    assert onex.calls == []


# S1: the onex TUI -----------------------------------------------------------


def _tui_dev(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("HOME", str(home))


async def test_s1_shift_tab_saves_cloud_and_a_new_onex_tui_remembers(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_omn27629 import (
        _app,
        _Runner,
    )

    _ready(home)
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("shift+tab")
        await pilot.pause()
    assert _is_saved_on()
    again = _app(_Runner([]))
    async with again.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert again._cloud is True
        await pilot.press("shift+tab")
        await pilot.pause()
    assert not _is_saved_on()


async def test_s1_a_new_onex_tui_starts_local_when_saved_cloud_cannot_run(
    home: Path,
) -> None:
    from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_omn27629 import (
        _app,
        _Runner,
    )

    _ready(home)
    _cloud_saved(True)
    _sign_out(home)
    app = _app(_Runner([]))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app._cloud is False
    assert _is_saved_on(), "the person's choice stays; it runs again after sign-in"


# S2: the onex CLI -----------------------------------------------------------


def _cli(*args: str) -> Result:
    from omnimarket.nodes.node_onex_setup_effect.cli_delegation import (
        delegation_group,
    )

    return CliRunner().invoke(delegation_group, ["cloud", *args])


def test_s2_delegation_cloud_on_and_off_save_the_choice(home: Path) -> None:
    _ready(home)
    on = _cli("on")
    assert on.exit_code == 0, on.output
    assert "Cloud is on for DEV" in on.output
    assert _is_saved_on()
    shown = _cli()
    assert shown.exit_code == 0
    assert "Cloud is on for DEV" in shown.output
    off = _cli("off")
    assert off.exit_code == 0
    assert "Cloud is off for DEV" in off.output
    assert not _is_saved_on()


def test_s2_delegation_cloud_on_refuses_when_it_cannot_run(home: Path) -> None:
    _cloud_key(home)
    refused = _cli("on")
    assert refused.exit_code != 0
    assert "Cloud needs you to sign in to DEV first" in refused.output
    assert "onex --dev login" in refused.output
    assert not _is_saved_on()


# P1-P3 (2026-12-19) --------------------------------------------------------
# A Claude Code prompt sent to onex cloud gets the task type `onex cloud delegate`
# picks, the same one a person typing that command gets (OMN-27629, OMN-21261 AC9).
#
# Seen 2026-12-19 on dev 427f54d1: the hook chose the cloud task type itself, from
# the prompt classifier's intent. For an intent with no task class (unknown, debug,
# database) it sent the first entry of the onex TUI's task type list, the label
# "Auto", and `onex cloud delegate` refused it ("'Auto' is not one of ..."), so the
# prompt never reached the cloud and ran on this computer. Where the intent did map,
# the two disagreed on half the prompts tried ("Summarize this changelog" went as
# refactor, not summarization).
#
# Failure modes, one test or more each:
#   P1  the hook sends a task type of its own, so the cloud runs a prompt as a
#       different type than `onex cloud delegate` would for the same text;
#   P2  the arguments the hook passes are refused by the real `onex cloud delegate`
#       before any request is made (the "Auto" refusal);
#   P3  a prompt whose intent has no task class does not reach the cloud.

# The prompts of the 2026-12-19 probe: the first two have no task class, the next
# two were sent as a different type than the cloud command picks.
_PROMPTS = [
    "Reply with the single word ok",
    "Why does my Python script raise KeyError: 'name'?",
    "Summarize this changelog for the team: fixed login, added ten providers, faster startup.",
    "Write the README section that explains how to install onex.",
    "Write a Python function that returns the n-th Fibonacci number.",
]


@pytest.mark.parametrize("prompt", _PROMPTS)
def test_p1_p3_the_prompt_reaches_the_cloud_with_no_task_type_of_the_hooks_own(
    onex: _Onex,
    home: Path,
    prompt: str,
) -> None:
    _ready(home)
    _cloud_saved(True)
    _ask(prompt)
    (call,) = onex.cloud_calls()
    assert prompt in call
    assert onex.local_calls() == [], "the cloud and this computer both ran it"
    assert "--task-type" not in call, (
        "the hook chose the task type; the cloud command must pick it, as it "
        f"does for a person (sent {call[call.index('--task-type') + 1]!r})"
    )


@pytest.mark.parametrize("prompt", _PROMPTS)
def test_p2_the_real_cloud_command_accepts_the_arguments_the_hook_passes(
    onex: _Onex,
    home: Path,
    tmp_path: Path,
    prompt: str,
) -> None:
    from omnimarket.cli.cli_cloud import cloud_group

    _ready(home)
    _cloud_saved(True)
    _ask(prompt)
    (call,) = onex.cloud_calls()
    key = tmp_path / "test-customer.key"
    key.write_text("onxk" + "_" + "0" * 24)
    # Nothing listens on port 9, so the run stops at the first request: what this
    # reads is whether the command took the hook's arguments at all.
    result = CliRunner().invoke(
        cloud_group,
        [*call[1:], "--api-key-file", str(key), "--base-url", "http://127.0.0.1:9"],
    )
    assert "Invalid value" not in result.output, result.output
    assert "No such option" not in result.output, result.output
    assert result.exit_code != 2, result.output


# Amendment 13 A2 changes the CLI's words only: the hook does what it did before.
@pytest.mark.parametrize(
    "line",
    [
        "DEV did not answer: check your internet connection, then try again.",
        "DEV gave no clear answer, so your task may have started: look at your "
        "dashboard before you send it again.",
        "DEV stopped answering, but your task may still finish: get it later with "
        "onex --dev cloud receipt 88ceab3f-37b3-4125-bc67-4c46a19eee5b.",
    ],
)
def test_cloud_error_lines_plain_the_hook_still_runs_the_task_here(
    line: str, onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=f"Error: {line}"
    )
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert "Cloud could not start this task" in said
    assert _is_saved_on()


# --- Amendments 14 and 16 (AC7): a cloud task that failed says why, in Claude Code ---
#
# The failure list and the sentences are in tests/unit/cli/test_cloud_failure_causes_omn27629.py.


def _hook_says(onex: _Onex, home: Path, **fields: object) -> str:
    _ready(home)
    _cloud_saved(True)
    failed: dict[str, object] = {
        "status": "failed",
        "response": None,
        "remediation": RAW_TEXT,
        "failure_code": "ONEX_DELEGATION_PROVIDER_ERROR",
        "failure_reason": f"something_else: {RAW_TEXT}",
    }
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        stdout=_cloud_doc(**(failed | fields)),
    )
    said = _ask()
    for raw in ("SYNTHETIC", "something_else", "ONEX_", " --model"):
        assert raw not in said
    return said


@pytest.mark.parametrize("cause", sorted(set(SENTENCES) - {OWN_SERVER}))
def test_cloud_failure_cause_in_the_hook(cause: str, onex: _Onex, home: Path) -> None:
    said = _hook_says(onex, home, failure_cause=cause)
    assert expected(cause, "DEV", "7f3c9a11") in said
    assert cause not in said
    assert "@claude" in said  # the other way to an answer stays named
    assert onex.local_calls() == []  # it ran in the cloud: not a second time here
    assert _is_saved_on()


@pytest.mark.parametrize("cause", ["timeout", "quality_gate_failed"])
def test_cloud_failure_cause_in_the_hook_names_no_text_above(
    cause: str, onex: _Onex, home: Path
) -> None:
    """The hook does not show the draft of a failed run, so no line may point at it."""
    said = _hook_says(onex, home, failure_cause=cause, response="SYNTHETIC_DRAFT")
    assert SENTENCES[cause] in said


@pytest.mark.parametrize("cause", sorted(KEY_SENTENCES))
def test_cloud_failure_cause_in_the_hook_the_provider_key(
    cause: str, onex: _Onex, home: Path
) -> None:
    """Nothing ran at the provider, so the task runs here; a refused key turns Cloud off."""
    said = _hook_says(onex, home, failure_cause=cause)
    assert KEY_SENTENCES[cause].format(where="DEV") in said
    assert "(run 7f3c9a11)" in said
    assert len(onex.local_calls()) == 1
    assert _is_saved_on() == (cause != "provider_auth_failed")


@pytest.mark.parametrize("stated", [{}, {"failure_cause": OWN_SERVER}])
def test_cloud_failure_cause_in_the_hook_your_own_server_runs_the_task_here(
    stated: dict[str, str], onex: _Onex, home: Path
) -> None:
    """Nothing ran at the provider, and only this computer can reach the server."""
    refused = key_refusal(EnumCustomerKeyRefusalReason.ADDRESS_NOT_PUBLIC)
    said = _hook_says(
        onex,
        home,
        failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
        failure_reason=refused["failure_reason"],
        **stated,
    )
    assert expected(OWN_SERVER, "DEV", "7f3c9a11") in said
    assert "provider key" not in said
    assert "To ask Claude, start your prompt" not in said  # only when nothing ran here
    assert "To ask Claude instead" in said  # the last line of every answer
    assert len(onex.local_calls()) == 1
    assert _is_saved_on()


@pytest.mark.parametrize("cause", ["unknown", "a_cause_of_tomorrow", "", 7, [], None])
def test_cloud_failure_cause_the_hook_does_not_know(
    cause: object, onex: _Onex, home: Path
) -> None:
    said = _hook_says(onex, home, failure_cause=cause)
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert "a_cause_of_tomorrow" not in said
    assert onex.local_calls() == []
    assert _is_saved_on()


def test_cloud_failure_cause_in_the_hook_an_older_onex_names_none(
    onex: _Onex, home: Path
) -> None:
    said = _hook_says(
        onex, home, failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"
    )
    assert KEY_SENTENCES["provider_credential_missing"].format(where="DEV") in said
    assert len(onex.local_calls()) == 1


@pytest.mark.parametrize(
    "reason", ["PROVIDER_BILLING (HTTP 402)", "PROVIDER_ACCOUNT_REFUSED"]
)
def test_cloud_failure_cause_in_the_hook_an_older_onex_blames_nobody(
    reason: str, onex: _Onex, home: Path
) -> None:
    said = _hook_says(onex, home, failure_reason=reason)
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert onex.local_calls() == []


@pytest.mark.parametrize(
    "reason",
    [
        EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH,
        EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH,
    ],
)
@pytest.mark.parametrize("stated", [{}, {"failure_cause": "unknown"}])
def test_cloud_failure_cause_in_the_hook_a_task_omninode_refused_does_not_run_here(
    reason: EnumCustomerKeyRefusalReason,
    stated: dict[str, str],
    onex: _Onex,
    home: Path,
) -> None:
    """OmniNode's own routing refused it: the team's key is not missing."""
    said = _hook_says(
        onex,
        home,
        failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
        failure_reason=key_refusal(reason)["failure_reason"],
        **stated,
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert onex.local_calls() == []
    assert _is_saved_on()


@pytest.mark.parametrize("cause", ["a_cause_of_tomorrow", 7, ["timeout"]])
def test_cloud_failure_cause_in_the_hook_a_newer_onex_is_not_guessed(
    cause: object, onex: _Onex, home: Path
) -> None:
    said = _hook_says(
        onex,
        home,
        failure_cause=cause,
        failure_code="ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
    )
    assert UNKNOWN_CAUSE.format(run="7f3c9a11") in said
    assert onex.local_calls() == []
    assert _is_saved_on()
