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
  T1  a task that the cloud took runs here a second time, whatever ends the wait
      (Amendment 26, points 1 and 2).
  T2  nobody can know if the cloud took the task, and it runs here.
  T3  the cloud certainly never took the task, and it runs nowhere.
  T4  words that a gateway sends make a task run here.
  T5  the onex command gets a new sentence, and nobody decides what it means here.
  T6  a place with a hyphen or brackets in its name is not recognised in a sentence.
  T7  nothing was sent, for a reason that the check before the run does not see.
  T8  a module of the hook loads only after another one (an import circle).
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import click
import httpx
import pytest
import yaml
from click.testing import CliRunner, Result
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.handlers.routing.customer_key_terminus import (
    EnumCustomerKeyRefusalReason,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers import (
    handler_cloud_run_end,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.nodes.node_onex_setup_effect.container.container_cloud_failure_cause import (
    CLOUD_FAILURE_CAUSE,
)
from omnimarket.projection import sqlite_database
from tests.helpers.operating_limits import LimitsStore
from tests.unit.cli.test_cli_cloud_sign_in_omn27629 import (
    _ACCEPTED,
    _closed_port,
    _done,
    _Gateway,
    _ours,
)
from tests.unit.cli.test_cloud_failure_causes_omn27629 import (
    KEY_SENTENCES,
    OWN_SERVER,
    RAW_TEXT,
    SENTENCES,
    UNKNOWN_CAUSE,
    expected,
    key_refusal,
)
from tests.unit.delegation import test_customer_model_list_omn28736 as cloud_runtime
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
    # Amendment 26: nobody knows if the cloud took it. It said "Ask again" (review 1, M2).
    assert _UNKNOWN in said, said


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
    onex: _Onex, home: Path, operating_limits_store: LimitsStore, limit: str | None
) -> None:
    """OMN-21261 AC9: a delegated run lasting up to the limit (240 s) is answered.

    Seen 2026-12-19: the cloud route waited 20 s less than the delegation's limit
    (220 s of 240), so a cloud run of 221-240 s was cut off. The wait is now the
    limit itself; the onex process is stopped inside the hook's own grace, so the
    hook still answers before its alarm (limit + grace) and Claude Code's.
    """
    from tests.helpers.operating_limits import HOOK_LIMITS

    grace = HOOK_LIMITS["grace_s"]

    if limit is not None:
        operating_limits_store.records["delegation_hook_limits"] = {
            **HOOK_LIMITS,
            "timeout_s": float(limit),
        }
    expected = float(limit) if limit is not None else HOOK_LIMITS["timeout_s"]
    _ready(home)
    _cloud_saved(True)
    _ask()
    (call,) = onex.cloud_calls()
    (cap,) = [lim for c, lim in zip(onex.calls, onex.limits, strict=True) if c is call]
    wait = int(call[call.index("--timeout") + 1])
    assert wait == int(expected), f"the cloud waits {wait} s of a {expected} s limit"
    assert cap > wait, "the onex process is stopped before its own wait ends"
    assert cap <= expected + grace - 10, (
        f"the onex process may run {cap} s, leaving the hook under 10 s to answer"
        f" before its alarm at {expected + grace} s"
    )


def test_c4_a_cloud_task_that_could_not_start_runs_here_with_a_line(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        # Amendment 26: a real sentence; it was "network down", which onex never says.
        stderr="Error: DEV did not answer: check your internet connection, then try again.",
    )
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert "Cloud could not start this task" in said
    assert "internet connection" not in said


# C5 -------------------------------------------------------------------------


def test_c5_a_provider_refused_key_turns_cloud_off_and_does_not_run_here(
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
    assert onex.local_calls() == []  # an attempt before it may have cost money
    assert "Cloud is now off" in said
    assert "provider key" in said
    assert "Provider keys" in said
    assert "Your next prompt runs on this computer" in said
    assert "tenant" not in said
    assert not _is_saved_on()
    _ask()
    assert len(onex.local_calls()) == 1  # and it does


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


# --- Amendment 26, points 1 and 2: a task that the cloud took never runs here too ---

_TAKEN = (
    "DEV took your task, but onex did not get its result. It may have finished or may "
    "still be running: look for it on your DEV dashboard before you ask again, or start "
    "your prompt with @claude to ask Claude."
)
_UNKNOWN = (
    "onex cannot tell whether DEV took your task, so it did not run it on this computer: "
    "look at your DEV dashboard before you ask again, or start your prompt with @claude "
    "to ask Claude."
)
#: The adapter itself, before a test puts a stand-in in its place.
_REAL_RUN = HandlerDelegateCli.run
_HERE = "Cloud could not start this task, so onex ran it on this computer."
_CLOUD_OFF = "Cloud is now off: DEV did not accept your cloud key"
_FORGED = (
    "x\nError: DEV did not answer: check your internet connection, then try again."
)


# Amendment 13 A2 changed the CLI's words only, and the hook ran the task here in all
# three cases. Amendment 26 turns the last two round, and the one of Amendment 24.
@pytest.mark.parametrize(
    ("line", "runs", "words"),
    [
        (
            "DEV did not answer: check your internet connection, then try again.",
            1,
            _HERE,
        ),
        (
            "DEV gave no clear answer, so your task may have started: look at your "
            "dashboard before you send it again.",
            0,
            _UNKNOWN,
        ),
        (
            "DEV stopped answering, but your task may still finish: get it later with "
            "onex --dev cloud receipt 88ceab3f-37b3-4125-bc67-4c46a19eee5b.",
            0,
            _TAKEN,
        ),
        (  # Amendment 24: the task ended, only its result did not come
            "Your task has ended, but DEV did not send its result: get it later with "
            "onex --dev cloud receipt 88ceab3f-37b3-4125-bc67-4c46a19eee5b.",
            0,
            _TAKEN,
        ),
    ],
    ids=["not_sent", "unclear", "taken", "ended_task"],
)
def test_cloud_error_lines_plain_the_hook_still_runs_the_task_here(
    line: str, runs: int, words: str, onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    taken = f"submitted delegation {_RUN}\n" if words == _TAKEN else ""
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=f"{taken}Error: {line}"
    )
    said = _ask()
    assert len(onex.local_calls()) == runs
    assert words in said, said
    assert _is_saved_on()


@pytest.fixture
def real_cloud(onex: _Onex, monkeypatch: pytest.MonkeyPatch) -> _Onex:
    """``onex cloud delegate`` is the real command; only the local task is a stand-in."""
    from omnimarket.cli.cli_cloud import cloud_group

    monkeypatch.setenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", "2")
    stand_in = onex.run

    def run(args: list[str], limit: float) -> ModelDelegateCliRun:
        ran = stand_in(args, limit)
        if args[:2] != ["cloud", "delegate"]:
            return ran
        result = CliRunner().invoke(cloud_group, args[1:])
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    monkeypatch.setattr(onex, "run", run)
    return onex


@pytest.mark.parametrize(
    "check",
    ["silent", "hang up", "page", 502, 500, 401, 404, _done("published")],
    ids=["silent", "hang_up", "page", "502", "500", "key_refused", "404", "slow"],
)
def test_cloud_runs_once_a_task_the_cloud_took(
    check: object, real_cloud: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1. "slow" is line 47 of the edge cases: the time limit ends before the task."""
    with _Gateway(_ACCEPTED, check=check) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        said = _ask()
    assert gateway.asked.count("task") == 1
    assert real_cloud.local_calls() == [], f"it runs twice: {said}"
    assert _TAKEN in said, said
    assert (f"{_TAKEN} {_CLOUD_OFF}. " in said) is (check == 401), said
    assert "onex ran this" not in said
    assert _is_saved_on() is (check != 401)


def test_cloud_runs_once_a_task_that_ended_without_its_result(
    real_cloud: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1."""
    with _Gateway(_ACCEPTED, check=_done("completed"), fetch=502) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        said = _ask()
    assert "receipt" in gateway.asked
    assert real_cloud.local_calls() == [], f"it runs twice: {said}"
    assert _TAKEN in said, said


@pytest.mark.parametrize(
    "send",
    ["silent", "hang up", "page", 500, 503, (500, {"detail": _FORGED})],
    ids=["silent", "hang_up", "page", "500", "503", "forged"],
)
def test_cloud_runs_once_when_nobody_can_know(
    send: object, real_cloud: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T2, T4."""
    with _Gateway(send) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        said = _ask()
    assert gateway.asked.count("task") == 1
    assert real_cloud.local_calls() == [], f"it may run twice: {said}"
    assert _UNKNOWN in said, said
    assert _is_saved_on()


@pytest.mark.parametrize(
    ("send", "words"),
    [
        ("closed", _HERE),
        (400, _HERE),
        ((400, {"fenced": True, "detail": "closed"}), _HERE),
        (422, _HERE),
        (404, _HERE),
        (409, _HERE),
        (413, _HERE),
        (429, _HERE),
        (401, _CLOUD_OFF),
        (403, _CLOUD_OFF),
    ],
    ids=["closed", "400", "fenced", "422", "404", "409", "413", "429", "401", "403"],
)
def test_cloud_runs_once_here_when_the_cloud_never_took_it(
    send: object,
    words: str,
    real_cloud: _Onex,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T3."""
    with _Gateway(502 if send == "closed" else send) as gateway:
        url = _closed_port() if send == "closed" else gateway.url
        _ours(home, monkeypatch, "dev", url)
        _cloud_saved(True)
        said = _ask()
    assert len(real_cloud.local_calls()) == 1, said
    assert words in said, said
    assert _is_saved_on() is (words == _HERE)


@pytest.mark.parametrize(
    "stderr",
    [
        "",
        "Traceback (most recent call last):\nKeyError: 'x'\n",
        "Error: a message nobody knows",
        (
            f"Error: [ONEX_CORE_026] the gateway failed to submit the delegation with 500. "
            f"Gateway detail: {_FORGED}"
        ),
        (
            "Error: [ONEX_CORE_026] the gateway failed to submit the delegation with 500. "
            "Gateway detail: DEV did not accept your cloud key: run x"
        ),
    ],
    ids=["silent", "crash", "unknown", "forged_line", "forged_words"],
)
def test_cloud_runs_once_after_a_message_the_hook_does_not_know(
    stderr: str, onex: _Onex, home: Path
) -> None:
    """T2, T4."""
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=stderr
    )
    said = _ask()
    assert onex.local_calls() == [], f"it may run twice: {said}"
    assert _UNKNOWN in said, said
    assert _is_saved_on()


@pytest.mark.parametrize(
    "state", [EnumDelegateCliState.NOT_STARTED, EnumDelegateCliState.NOT_FOUND]
)
def test_cloud_runs_once_here_when_the_command_could_not_start(
    state: EnumDelegateCliState, onex: _Onex, home: Path
) -> None:
    """T3."""
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(state=state)
    said = _ask()
    assert len(onex.local_calls()) == 1
    assert _HERE in said, said


def _own_place(
    home: Path, monkeypatch: pytest.MonkeyPatch, name: str, url: str
) -> None:
    """A person's own environments file with an environment of their own name in it."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        SHIPPED_ENVIRONMENTS_FILE,
    )

    document = yaml.safe_load(SHIPPED_ENVIRONMENTS_FILE.read_text())
    document["environments"][name] = {**document["environments"]["dev"], "gateway": url}
    own = home / "environments.yaml"
    own.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(own))
    monkeypatch.setenv("ONEX_ENV", name)
    _sign_in(home, name)
    _cloud_key(home, url)
    _cloud_saved(True, name)


@pytest.mark.parametrize("name", ["acme-prod", "acme.eu", "équipe 7 (test)"])
@pytest.mark.parametrize("send", ["closed", 401])
def test_cloud_runs_once_here_whatever_the_place_is_called(
    send: object,
    name: str,
    real_cloud: _Onex,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T6, T3."""
    with _Gateway(502 if send == "closed" else send) as gateway:
        url = _closed_port() if send == "closed" else gateway.url
        _own_place(home, monkeypatch, name, url)
        said = _ask()
    assert len(real_cloud.cloud_calls()) == 1
    assert len(real_cloud.local_calls()) == 1, said
    assert _is_saved_on(name) is (send == "closed")


@pytest.mark.parametrize(
    "how",
    ["no_address", "no_key_file", "open_key_file", "empty_key_file", "typed_address"],
)
def test_cloud_runs_once_here_when_a_setting_stops_the_command(
    how: str,
    real_cloud: _Onex,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T7, T3: the check before the run reads the saved key only."""
    file = tmp_path / "test-customer.key"
    with _Gateway(502) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        if how == "no_address":
            monkeypatch.setenv("ONEX_API_KEY", "onxk" + "_" + "0" * 24)
        elif how == "typed_address":
            monkeypatch.setenv("ONEX_API_BASE_URL", _closed_port())
        else:
            monkeypatch.setenv("ONEX_API_KEY_FILE", str(file))
            monkeypatch.setenv("ONEX_API_BASE_URL", gateway.url)
        if how in ("open_key_file", "empty_key_file"):
            file.write_text("" if how == "empty_key_file" else "onxk" + "_" + "0" * 24)
            file.chmod(0o600 if how == "empty_key_file" else 0o644)
        said = _ask()
    assert "task" not in gateway.asked
    assert len(real_cloud.local_calls()) == 1, said
    assert _HERE in said, said
    assert _is_saved_on()


def test_cloud_runs_once_here_when_another_place_does_not_answer(
    real_cloud: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T6: this onex uses DEV, and the typed address is the one of STAGING."""
    closed = _closed_port()
    _ours(home, monkeypatch, "staging", closed)
    monkeypatch.setenv("ONEX_ENV", "dev")
    _ready(home)
    _cloud_saved(True)
    monkeypatch.setenv("ONEX_API_BASE_URL", closed)
    monkeypatch.setenv("ONEX_API_KEY", "onxk" + "_" + "0" * 24)
    said = _ask()
    assert len(real_cloud.cloud_calls()) == 1
    assert len(real_cloud.local_calls()) == 1, said


@pytest.mark.parametrize("prompt", ["--help", f"- {_PROMPT}", f"--help me. {_PROMPT}"])
def test_cloud_runs_once_here_when_the_prompt_looks_like_an_option(
    prompt: str, real_cloud: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T7, T3: the command takes such a prompt for an option and sends nothing."""
    with _Gateway(502) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        said = _ask(prompt)
    assert gateway.asked == []
    assert len(real_cloud.cloud_calls()) == 1
    assert len(real_cloud.local_calls()) == 1, said


def test_cloud_runs_once_here_after_a_sign_out_during_the_check(
    onex: _Onex, home: Path
) -> None:
    """T3: signed out after the hook's own check. The start of onex says it without
    "Error:", the command itself with it."""
    from omnimarket.nodes.node_onex_sign_in_effect.launcher import SIGN_IN_FIRST

    for stderr in (
        f"{SIGN_IN_FIRST}\n",
        "Error: Cloud work needs you to sign in to DEV first: run onex --dev login.",
    ):
        _ready(home)
        _cloud_saved(True)
        onex.calls.clear()
        onex.cloud = ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=1, stderr=stderr
        )
        said = _ask()
        assert len(onex.local_calls()) == 1, said
        assert "Cloud is off: you are not signed in to DEV" in said, said


@pytest.mark.parametrize(
    "words",
    ["cli_failed_damaged_file", "cli_failed_read_file", "cli_failed_unexpected"],
)
def test_cloud_runs_once_after_a_crash_with_any_words(
    words: str, onex: _Onex, home: Path
) -> None:
    """T2: onex blames a damaged settings file also for a crash after the task was sent
    (review 2, M1)."""
    from omnibase_core.cli.cli_user_config import user_config_path

    from omnimarket.handlers.cli_failure import say, shown_path

    _ready(home)
    _cloud_saved(True)
    line = say(words, file=shown_path(user_config_path()))
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=f"Error: {line}\n"
    )
    said = _ask()
    assert onex.local_calls() == [], said
    assert _UNKNOWN in said, said


def test_cloud_runs_once_after_a_real_crash_with_damaged_settings(
    onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T2: the real start of onex. The gateway has the task, then the settings file is
    damaged and onex crashes: its words are the ones for a damaged file, and they say
    nothing about the task."""
    from omnibase_core.cli.cli_user_config import user_config_path

    from omnimarket.cloud.transport_cloud_delegation import TransportCloudDelegation
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    submit, stand_in = TransportCloudDelegation.submit, onex.run

    def crash(self: TransportCloudDelegation, **task: Any) -> None:
        submit(self, **task)
        user_config_path().write_text("a: [", encoding="utf-8")
        raise RecursionError("an answer nested too deeply")

    @click.command(
        context_settings={"ignore_unknown_options": True, "help_option_names": []}
    )
    @click.argument("words", nargs=-1, type=click.UNPROCESSED)
    def real_onex(words: tuple[str, ...]) -> None:
        launcher.main(words)

    said_by_onex: list[str] = []

    def run(args: list[str], limit: float) -> ModelDelegateCliRun:
        ran = stand_in(args, limit)
        if args[:2] != ["cloud", "delegate"]:
            return ran
        result = CliRunner().invoke(real_onex, args)
        said_by_onex.append(result.stderr)
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    monkeypatch.setattr(TransportCloudDelegation, "submit", crash)
    monkeypatch.setattr(onex, "run", run)
    with _Gateway(_ACCEPTED) as gateway:
        _ours(home, monkeypatch, "dev", gateway.url)
        _cloud_saved(True)
        said = _ask()
    assert gateway.asked.count("task") == 1, said_by_onex
    assert "It may be damaged" in said_by_onex[0], said_by_onex
    assert onex.local_calls() == [], said
    assert _UNKNOWN in said, said


@pytest.mark.parametrize("taken", [True, False])
def test_cloud_runs_once_says_it_also_when_the_choice_cannot_be_saved(
    taken: bool, onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1, T3: a refused key and a full disk. The sentence still comes, and it does not say
    that Cloud is off, because it is not."""
    _ready(home)
    _cloud_saved(True)

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(handler_cloud_run_end, "save_cloud", full)
    first = f"submitted delegation {_RUN}\n" if taken else ""
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED,
        exit_code=1,
        stderr=f"{first}Error: DEV did not accept your cloud key: run onex --dev cloud login.",
    )
    said = _ask()
    assert len(onex.local_calls()) == (0 if taken else 1), said
    assert (_TAKEN if taken else _HERE) in said, said
    assert "Cloud is now off" not in said


@pytest.mark.parametrize(
    "words",
    [
        "did not answer: check your internet connection",
        "ACME did not answer: check your internet connection",
        (
            "[ONEX_CORE_001] the gateway failed to submit the delegation with 500. "
            "DEV did not answer: check your internet connection"
        ),
        "the gateway said /tmp/x is mode 0644; it must be 0600 (owner-only).",
        (
            "[ONEX_CORE_001] the gateway failed to submit the delegation with 500. "
            "/tmp/x is empty \u2014 it must contain the onxk_ API key."
        ),
        "x\nUsage: onex cloud delegate",
        "x\nSign in first: run onex login.",
    ],
)
def test_cloud_runs_once_words_at_another_place_mean_nothing(
    words: str, onex: _Onex, home: Path
) -> None:
    """T4: only a name that this computer knows may stand before the words."""
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=f"Error: {words}\n"
    )
    said = _ask()
    assert onex.local_calls() == [], said
    assert _UNKNOWN in said, said


@pytest.mark.parametrize(
    ("body", "limit", "words"),
    [
        (
            f"echo 'submitted delegation {_RUN}' >&2; printf 'x\\227\\n' >&2; exit 1",
            20,
            _TAKEN,
        ),
        ("printf 'x\\227\\n' >&2; exit 1", 20, _UNKNOWN),
        (
            f"echo 'submitted delegation {_RUN}' >&2; printf 'x\\227\\n' >&2; exec sleep 60",
            1,
            _TAKEN,
        ),
        ("exec sleep 60", 1, _UNKNOWN),
    ],
    ids=["taken_unreadable", "unreadable", "taken_stopped", "stopped"],
)
def test_cloud_runs_once_with_a_real_process(
    body: str,
    limit: float,
    words: str,
    onex: _Onex,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1, T2: a letter that the hook cannot read, and a command that the hook stops."""
    command = tmp_path / "onex"
    command.write_text(f"#!/bin/sh\n{body}\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    def run(self: HandlerDelegateCli, args: list[str], _: float) -> ModelDelegateCliRun:
        if args[:2] != ["cloud", "delegate"]:
            return onex.run(args, _)
        return _REAL_RUN(HandlerDelegateCli(onex=command), args, limit)

    monkeypatch.setattr(HandlerDelegateCli, "run", run)
    _ready(home)
    _cloud_saved(True)
    said = _ask()
    assert onex.local_calls() == [], said
    assert words in said, said


@pytest.mark.parametrize(
    "ran",
    [
        {"state": EnumDelegateCliState.TIMED_OUT},
        {"stderr": f"submitted delegation {_RUN}\nError: x"},
        {
            "stderr": f"submitted delegation {_RUN}\n"
            "Error: DEV did not accept your cloud key: run onex --dev cloud login."
        },
        {"stderr": "Error: x"},
        None,
    ],
    ids=["stopped", "taken", "key_refused", "unknown", "failed_run"],
)
def test_cloud_runs_once_the_way_to_claude_is_told_once(
    ran: dict[str, Any] | None, onex: _Onex, home: Path
) -> None:
    """T3: it stood twice below every line that brings no answer (review 3, point 6)."""
    if ran is None:
        said = _hook_says(onex, home, failure_cause="timeout")
    else:
        _ready(home)
        _cloud_saved(True)
        onex.cloud = ModelDelegateCliRun(
            **{"state": EnumDelegateCliState.EXITED, "exit_code": 1, **ran}
        )
        said = _ask()
    assert onex.local_calls() == [], said
    assert said.count("start your prompt with @claude") == 1, said


_HOOK = "omnimarket.nodes.node_hook_delegate_effect"
_HOOK_MODULES = sorted(
    {
        entry["handler"]["module"]
        for entry in yaml.safe_load(
            Path(cli_claude_hook.__file__).with_name("contract.yaml").read_text()
        )["handler_routing"]["handlers"]
    }
    | {
        f"{_HOOK}.handlers.cloud_route",
        f"{_HOOK}.container.container_cloud_run_end",
        f"{_HOOK}.container.container_hook_delegate",
    }
)


@pytest.mark.parametrize("module", _HOOK_MODULES, ids=lambda m: m.rsplit(".", 1)[-1])
def test_cloud_runs_once_each_module_of_the_hook_loads_first(module: str) -> None:
    """T8: the runtime loads a handler by the name in the contract, before anything else of
    the node: an import circle shows only then (review 6, M1)."""
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-600:]


#: T5: what each sentence of the onex command means for a task that has no
#: "submitted delegation" line: True runs it here, False does not.
_MEANS: dict[str, bool] = {
    "DEV needs a cloud key: run onex --dev cloud login": True,
    "Your saved cloud key is for STAGING, not DEV: run onex": True,
    "onex cannot tell which gateway to use": True,
    "DEV did not accept your cloud key: run onex": True,
    "Cloud work needs you to sign in to DEV first: run onex": True,
    "DEV did not answer: check your internet connection": True,
    "DEV gave no clear answer, so your task may have started: look": False,
    "DEV stopped answering, but your task may still finish: get": False,
    "Your task has ended, but DEV did not send its result: get it later with ": False,
    "Only your own models may get a task now, so nothing was sent to OmniNode": True,
    "this computer holds a client-credential pair, not the": True,
    "[ONEX_CORE_001] the prompt is 70000 characters and this gateway's "
    "'delegation-inference' contract declares a maximum of 65536": True,
    "an API key was given but no base URL. Pass --base-url": True,
    "no API key file at /keys/test.key.": True,
    "/keys/test.key is mode 0644; it must be 0600 (owner-only).": True,
    "/keys/test.key is empty \u2014 it must contain the onxk_ API key.": True,
    "onex could not pick a task type. Choose one with --task-type.": True,
}
#: Sentences of the same files that the hook cannot meet: other commands, options that it
#: never gives, and a missing key, which the hook's own check finds before the run.
_NOT_FOR_THE_HOOK = (
    "--api-key-stdin is required",
    "no API key on stdin",
    "onex cannot tell which gateway this key belongs to",
    "--max-poll-interval (",
    " No machine credential and no API key: either run",
)


@pytest.mark.parametrize("line", _MEANS)
def test_cloud_runs_once_each_sentence_of_the_command_has_a_meaning(
    line: str, onex: _Onex, home: Path
) -> None:
    """T5."""
    _ready(home)
    _cloud_saved(True)
    onex.cloud = ModelDelegateCliRun(
        state=EnumDelegateCliState.EXITED, exit_code=1, stderr=f"Error: {line} ..."
    )
    _ask()
    assert len(onex.local_calls()) == _MEANS[line]


def test_cloud_runs_once_no_sentence_of_the_command_is_forgotten() -> None:
    """T5: a new sentence of the command has to be decided in ``_MEANS``."""
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import CLOUD_OWN_LINES
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    for own in CLOUD_OWN_LINES:
        assert any(own in line for line in _MEANS), own
    said = {
        name: re.split(r"[:{]", re.sub(r"^\{where\}", "DEV", str(words)))[0]
        for name, words in tui_design().words.items()
        if name.startswith("cloud_cli_") and "gateway" not in name
    }
    at_address = said.pop("cloud_cli_no_answer_at_address")
    assert at_address == said["cloud_cli_no_answer"]
    assert said, "no sentence was read"
    for name, start in said.items():
        assert any(line.startswith(start) for line in _MEANS), (name, start)
    for name in ("cloud_key_file_empty", "cloud_machine_credential"):
        fixed = max(re.split(r"\{\w+\}", str(tui_design().words[name])), key=len)
        assert any(fixed[:40] in line for line in _MEANS), name


def test_cloud_runs_once_no_sentence_in_the_code_is_forgotten() -> None:
    """T5: the same for the sentences that stand in the code of the command."""
    from omnimarket.cli import cli_cloud
    from omnimarket.nodes.node_onex_setup_effect.handlers import cloud_task_type
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import (
        cloud_delegate_credential,
    )

    found = [cloud_task_type.TASK_TYPE_UNAVAILABLE]
    for module in (cli_cloud, cloud_task_type, cloud_delegate_credential):
        for call in ast.walk(ast.parse(Path(str(module.__file__)).read_text())):
            if not isinstance(call, ast.Call) or not call.args:
                continue
            named = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if named not in ("_fail", "ClickException", "MachineCredentialMissing"):
                continue
            text = call.args[0]
            parts = text.values if isinstance(text, ast.JoinedStr) else [text]
            fixed = [str(p.value) for p in parts if isinstance(p, ast.Constant)]
            if fixed:
                found.append(fixed[0])
    assert len(found) >= 8, found
    for start in found:
        known = (*_MEANS, *_NOT_FOR_THE_HOOK)
        assert any(start[:30] in line or line in start for line in known), start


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
        "total_tokens": 0,  # onex has always sent it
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


def test_cloud_failure_cause_in_the_hook_no_provider_key(
    onex: _Onex, home: Path
) -> None:
    """Nothing ran at a provider, so the task runs here."""
    said = _hook_says(onex, home, failure_cause="provider_credential_missing")
    sentence = KEY_SENTENCES["provider_credential_missing"]
    assert sentence.format(where="DEV") in said
    assert "(run 7f3c9a11)" in said
    assert len(onex.local_calls()) == 1
    assert _is_saved_on()


@pytest.mark.parametrize("tokens", [0, 1600])
def test_cloud_pays_once_a_refused_provider_key_never_runs_here(
    tokens: int, onex: _Onex, home: Path
) -> None:
    """The receipt cannot show an attempt that brought no usage numbers, so 0 tokens
    do not prove that nothing was paid."""
    said = _hook_says(
        onex, home, failure_cause="provider_auth_failed", total_tokens=tokens
    )
    assert onex.local_calls() == [], said
    assert (
        "Cloud is now off: the model provider refused your team's provider key on DEV."
        in said
    )
    assert "did not run this prompt on this computer" in said
    assert "Your next prompt runs on this computer" in said
    assert "@claude" in said
    assert "(run 7f3c9a11)" in said
    assert not _is_saved_on()


@pytest.mark.parametrize("tokens", [1, 1600, None, "0"])
@pytest.mark.parametrize("cause", ["provider_credential_missing", OWN_SERVER])
def test_cloud_pays_once_a_task_that_used_tokens_does_not_run_here(
    cause: str, tokens: object, onex: _Onex, home: Path
) -> None:
    """A run can lose its key, or find its server not public, after a paid attempt.
    Tokens that onex cannot read prove nothing either."""
    said = _hook_says(onex, home, failure_cause=cause, total_tokens=tokens)
    assert onex.local_calls() == [], said
    assert "onex ran this on this computer" not in said
    assert "(run 7f3c9a11)" in said
    assert "@claude" in said
    assert _is_saved_on()


def _a_200(text: str, finish: str, *, usage: bool = True) -> httpx.Response:
    used = {"prompt_tokens": 900, "completion_tokens": 700, "total_tokens": 1600}
    return httpx.Response(
        200,
        json={
            "id": "x",
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": finish,
                }
            ],
            **({"usage": used} if usage else {}),
        },
    )


_GATEWAY_OF_DEV = "https://api.dev.omninode.ai"
_KEY_GONE = (401, '{"error": {"message": "Invalid API key"}}')
#: The models of the run, what the provider answers before it refuses the key, the
#: person's own output limit, and the tokens that the receipt shows.
_BEFORE_THE_REFUSAL: dict[str, tuple[str, list[Any], int | None, int]] = {
    "the first attempt": ("a", [], None, 0),
    "cut answer, next model": ("ab", [("cut", "length")], None, 1600),
    "cut answer, higher limit": ("a", [("cut", "length")], 256, 1600),
    "empty paid answer, next model": ("ab", [("", "stop")], None, 1600),
    "no answer in time, next model": ("ab", [httpx.ReadTimeout("slow")], None, 0),
    "busy, next model": ("ab", [cloud_runtime.BUSY], None, 0),
    "answer without usage, next model": ("ab", [("", "stop", False)], None, 0),
    "no answer in time, same model": ("a", [httpx.ReadTimeout("slow")], None, 0),
    "empty paid answer, same model": ("a", [("", "stop")], None, 1600),
}


def _hook_reads(end: Any, onex: _Onex, home: Path, *, code: str | None = None) -> str:
    """The end of a cloud run goes through onex's own receipt and reading to the hook."""
    receipt = ModelCloudDelegationReceipt(
        workflow_id=uuid4(),
        tenant_id=uuid4(),
        correlation_id=end.correlation_id,
        workflow_type="delegation",
        status="failed",
        submitted_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
        terminal_model_used=end.model_used,
        terminal_total_tokens=end.total_tokens,
        terminal_latency_ms=end.latency_ms,
        result_content=None,
        terminal_failure_reason=end.failure_reason,
        terminal_failure_code=code,
        event_count=1,
        projection_row_hash="h",
        terminal_event_hash="h",
        verifier="v",
    )
    cause = CLOUD_FAILURE_CAUSE.of_receipt(receipt, _GATEWAY_OF_DEV, receipt)
    return _hook_says(
        onex,
        home,
        failure_code=code,
        failure_reason=receipt.terminal_failure_reason,
        failure_cause=cause.cause.value,
        total_tokens=receipt.terminal_total_tokens,
    )


@pytest.mark.usefixtures("stub_provider_quota_reader")
@pytest.mark.parametrize("before", _BEFORE_THE_REFUSAL)
def test_cloud_pays_once_whatever_came_before_the_refused_key(
    before: str, onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud's own workflow and call step make the end of the run, and onex reads it.
    Only the answers of the provider are made up."""
    models, first, limit, tokens = _BEFORE_THE_REFUSAL[before]
    if limit is not None:
        request = partial(cloud_runtime.ModelDelegationRequest, max_tokens=limit)
        monkeypatch.setattr(cloud_runtime, "ModelDelegationRequest", request)
    answers = [
        _a_200(a[0], a[1], usage=len(a) == 2) if isinstance(a, tuple) else a
        for a in first
    ] + [_KEY_GONE]
    run = cloud_runtime._Run(tuple(models), lambda _model, _nth: answers.pop(0))
    end = run.ended
    assert end is not None
    assert (answers, len(run.called)) == ([], len(first) + 1)
    assert end.terminal_failure_reason == "provider_key_rejected"
    assert end.total_tokens == tokens
    said = _hook_reads(end, onex, home)
    assert onex.local_calls() == [], said
    assert "Your next prompt runs on this computer" in said
    assert not _is_saved_on()


@pytest.mark.usefixtures("stub_provider_quota_reader")
@pytest.mark.parametrize(
    "refused",
    [
        EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED,
        EnumCustomerKeyRefusalReason.ADDRESS_NOT_PUBLIC,
    ],
)
def test_cloud_pays_once_a_paid_attempt_before_a_route_that_is_refused(
    refused: EnumCustomerKeyRefusalReason, onex: _Onex, home: Path
) -> None:
    """A run without a model list looks for its route again after a paid empty answer."""
    code = "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"
    run = cloud_runtime._Run(
        ("a",), lambda _model, _nth: _a_200("", "stop"), knows_the_list=False
    )
    assert run.asked_for_another_route
    routing = next(
        topic
        for topic, leg in handler_delegation_workflow._BOUNDARY_FAILURE_LEGS.items()
        if not leg.routing_decision_present and "routing" in topic
    )
    events = run.handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=run.id,
            failure_class="CustomerKeyRefusedError",
            failure_code=code,
            retryable=False,
            failure_reason=key_refusal(refused)["failure_reason"],
            origin_topic=routing,
            terminalized_at=datetime.now(UTC),
        )
    )
    end = next(e for e in events if isinstance(e, ModelDelegationResult))
    assert (run.called, end.total_tokens) == (["a"], 1600)
    said = _hook_reads(end, onex, home, code=code)
    assert onex.local_calls() == [], said
    assert _is_saved_on()


def test_cloud_runs_once_a_refused_provider_key_is_told_also_on_a_full_disk(
    onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T3: Cloud cannot be saved off, so no line says that it is off. The hook ended
    without a word here (review 3)."""

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(handler_cloud_run_end, "save_cloud", full)
    said = _hook_says(onex, home, failure_cause="provider_auth_failed")
    assert onex.local_calls() == [], said
    assert "The model provider refused your team's provider key on DEV." in said, said
    assert "(run 7f3c9a11)" in said, said
    assert "Cloud is now off" not in said
    assert "Your next prompt runs on this computer" not in said  # Cloud is still on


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
