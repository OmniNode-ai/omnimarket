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
  C3  a prompt whose task type the cloud does not take is sent anyway.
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

from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.projection import sqlite_database
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _STAGING_GATEWAY,
    _cloud_key,
    _sign_in,
    _sign_out,
)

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
        self.cloud = ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=_cloud_doc()
        )

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append(args)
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


def _task_type(call: list[str]) -> str:
    return call[call.index("--task-type") + 1]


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
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import task_types

    _ready(home)
    _cloud_saved(True)
    said = _ask()
    assert onex.local_calls() == [], "paid twice: the cloud and this computer"
    (call,) = onex.cloud_calls()
    assert _PROMPT in call
    assert "--json" in call
    assert _task_type(call) in task_types()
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
    assert "paste one from your OmniNode dashboard" in said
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


# C3 -------------------------------------------------------------------------


def test_c3_a_task_type_the_cloud_does_not_take_runs_here_and_says_so(
    onex: _Onex, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_hook_delegate_effect.handlers import cloud_route

    _ready(home)
    _cloud_saved(True)
    monkeypatch.setattr(cloud_route, "task_types", lambda: ["review"])
    monkeypatch.setattr(cloud_route, "_intent_task_type", lambda _intent: "research")
    said = _ask()
    assert onex.cloud_calls() == []
    assert "The cloud does not take research tasks" in said
    assert _LOCAL_ANSWER in said


def test_c3_an_intent_maps_to_its_cloud_task_type_else_the_default() -> None:
    from omnimarket.nodes.node_hook_delegate_effect.handlers.cloud_route import (
        cloud_task_type,
    )

    assert cloud_task_type("implement", ["summarization", "code_generation"]) == (
        "code_generation"
    )
    assert cloud_task_type("", ["summarization", "code_generation"]) == "summarization"
    assert cloud_task_type("chit-chat", ["summarization"]) == "summarization"
    assert cloud_task_type("implement", ["summarization"]) is None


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
    assert "The cloud task on DEV did not finish (run 7f3c9a11)" in said
    assert "provider text" not in said
    assert _is_saved_on()


def test_c4_the_cloud_wait_ends_inside_the_hooks_own_limit(
    onex: _Onex, home: Path
) -> None:
    _ready(home)
    _cloud_saved(True)
    _ask()
    (call,) = onex.cloud_calls()
    assert int(call[call.index("--timeout") + 1]) < 240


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
        stderr="Error: DEV did not accept your cloud key: run onex --dev cloud login --api-key-stdin and paste a new one from your OmniNode dashboard.",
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
