# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prompt hook keeps, routes or passes a prompt through, and counts each per day (OMN-27560).

Failure modes:
  K1  a prompt naming a local file path or needing the session's files is routed.
  K2  a self-contained text prompt is not routed.
  K3  a time limit or a failed runner blocks the prompt, or leaves no count.
  K4  the per-day counter does not show routed, kept and failed.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers import handler_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.nodes.node_hook_delegate_effect.routing_log import daily_counts
from omnimarket.nodes.node_onex_setup_effect.cli_delegation import delegation_group
from omnimarket.projection import sqlite_database

pytestmark = pytest.mark.unit

_PROMPT = (
    "Explain this text: a mutex has a single owner, while a semaphore only"
    " counts available permits."
)
_FILE_PROMPT = "Read the notes in /tmp/notes.txt and list the open items."
_SESSION_PROMPT = "Fix the failing test in my repo and run it again."
_ANSWER = "A mutex has an owner; a semaphore counts permits."


class _Delegate:
    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[list[str]] = []
        self.delay = delay

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append(args)
        time.sleep(self.delay)
        document = {
            "run_id": f"run-{len(self.calls)}",
            "result": {"response": _ANSWER, "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(document)
        )


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    store = tmp_path / "evidence" / "delegation.sqlite"
    store.parent.mkdir()
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", store)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    for name in (
        "ONEX_HOOKS_MASK",
        "OMNIBASE_ENV_FILE",
        "OMNICLAUDE_HOOKS_DISABLED",
        "PRE_TOOL_DELEGATION_DISABLED",
        "ONEX_HOOK_DELEGATE_TIMEOUT_S",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return folder


@pytest.fixture
def delegate(monkeypatch: pytest.MonkeyPatch) -> _Delegate:
    made = _Delegate()
    monkeypatch.setattr(
        HandlerDelegateCli, "run", lambda _self, args, limit: made.run(args, limit)
    )
    return made


def _payload(prompt: str) -> str:
    return json.dumps(
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "session-1",
            "prompt": prompt,
        }
    )


def _run(prompt: str) -> Result:
    result = CliRunner().invoke(
        cli_claude_hook.delegation_hook_command, input=_payload(prompt)
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == "", result.stderr
    return result


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _counts(routed: int, kept: int, failed: int) -> dict[str, int]:
    return {"routed": routed, "kept": kept, "failed": failed}


@pytest.mark.parametrize("prompt", [_FILE_PROMPT, _SESSION_PROMPT])
def test_a_prompt_that_needs_the_session_files_is_kept(
    delegate: _Delegate, prompt: str
) -> None:
    """K1."""
    assert _run(prompt).stdout == ""
    assert delegate.calls == []
    assert daily_counts() == {_today(): _counts(0, 1, 0)}


def test_a_self_contained_prompt_is_routed(delegate: _Delegate) -> None:
    """K2."""
    assert _ANSWER in _run(_PROMPT).stdout
    assert len(delegate.calls) == 1
    assert daily_counts() == {_today(): _counts(1, 0, 0)}


def test_a_run_past_the_limit_passes_the_prompt_and_counts_failed(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K3."""
    delegate.delay = 5.0
    monkeypatch.setenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", "0.2")
    monkeypatch.setattr(cli_claude_hook, "GRACE_SECONDS", 0.2)
    assert _run(_PROMPT).stdout == ""
    assert daily_counts() == {_today(): _counts(0, 0, 1)}


def test_a_failed_runner_passes_the_prompt_and_counts_failed(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K3."""

    def boom(*_args: object) -> None:
        raise KeyError(_PROMPT)

    monkeypatch.setattr(handler_claude_hook.TaskClassifier, "is_delegatable", boom)
    assert _run(_PROMPT).stdout == ""
    assert delegate.calls == []
    assert daily_counts() == {_today(): _counts(0, 0, 1)}


def test_the_counter_shows_routed_kept_and_failed_per_day(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K4."""
    _run(_PROMPT)
    _run(_FILE_PROMPT)
    with monkeypatch.context() as patch:

        def boom(*_args: object) -> None:
            raise KeyError(_PROMPT)

        patch.setattr(handler_claude_hook.TaskClassifier, "is_delegatable", boom)
        _run(_PROMPT)
    result = CliRunner().invoke(delegation_group, ["log", "--daily", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {_today(): _counts(1, 1, 1)}
    plain = CliRunner().invoke(delegation_group, ["log", "--daily"])
    assert f"{_today()} routed=1 kept=1 failed=1" in plain.output


def test_an_empty_store_has_no_days(delegate: _Delegate) -> None:
    """K4."""
    assert daily_counts() == {}
