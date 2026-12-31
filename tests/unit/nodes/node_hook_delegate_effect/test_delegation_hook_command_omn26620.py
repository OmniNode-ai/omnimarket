# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex delegation-hook``: the customer plugin's one prompt hook (OMN-26620 AC98).

Failure modes:
  C1  an answered prompt does not reach Claude Code as hook output, or the log
      holds the prompt's text.
  C2  the switch is off and a model is still called, or history is lost.
  C3  a kill switch variable is ignored.
  C4  a prompt holding a key is sent to a model.
  C5  a broken gate or classifier sends the prompt, or shows an error.
  C6  any failure exits non-zero or writes to the user: exit 2 blocks a prompt.
  C7  something printed on the way becomes Claude's context.
  C8  a run past the time limit is not given up.
  C8 also covers a delegation that times out and an input left open.
  E1  the hooks.json line blocks or alters a prompt when onex is missing, too
      old or crashing.
  E2  the installed onex does not resolve the command for a customer.
  G1  the gate is behind the one the hook used.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers import handler_claude_hook
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    OUTPUT_BORDER,
    HandlerPromptDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.projection import sqlite_database
from tests.helpers.operating_limits import LimitsStore

pytestmark = pytest.mark.unit

# Self-contained, so the router delegates it.
_PROMPT = (
    "Explain this text: a mutex has a single owner, while a semaphore only"
    " counts available permits."
)
_ANSWER = "A mutex has an owner; a semaphore counts permits."
#: The line the customer plugin's hooks.json runs, as given to its owner.
_LINE = (
    "out=$(ONEX_CLI_SHOW_ALL_COMMANDS=1 onex delegation-hook 2>/dev/null)"
    " && printf '%s' \"$out\" || true"
)


class _Delegate:
    """Stands in for the ``onex delegate`` process and records each call."""

    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[list[str]] = []
        self.delay = delay

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append(args)
        print("a stray line from the run")  # C7
        time.sleep(self.delay)
        document = {
            "run_id": f"run-{len(self.calls)}",
            "result": {"response": _ANSWER, "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=0,
            stdout=json.dumps(document),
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


def _payload(prompt: str = _PROMPT, **fields: str) -> str:
    return json.dumps(
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "session-1",
            "prompt": prompt,
            **fields,
        }
    )


def _run(stdin: str) -> Result:
    result = CliRunner().invoke(cli_claude_hook.delegation_hook_command, input=stdin)
    assert result.exit_code == 0, result.output
    assert result.stderr == "", result.stderr
    return result


def _log(tmp_path: Path) -> str:
    path = tmp_path / "state/hooks/logs/pre-tool-delegation.log"
    return path.read_text() if path.exists() else ""


def _context(result: Result) -> str:
    document = json.loads(result.stdout)
    assert document["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    return str(document["hookSpecificOutput"]["additionalContext"])


def test_an_answered_prompt_is_hook_output(delegate: _Delegate, tmp_path: Path) -> None:
    """C1, C7."""
    result = _run(_payload())
    assert _ANSWER in _context(result)
    assert len(delegate.calls) == 1
    assert "answered" in _log(tmp_path)
    assert "mutex" not in _log(tmp_path)


def test_the_switch_off_hands_over_history_once_and_calls_nothing(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2."""
    _run(_payload())
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    assert _ANSWER in _context(_run(_payload()))
    assert _run(_payload()).stdout == ""
    assert len(delegate.calls) == 1


def test_the_saved_switch_is_read(delegate: _Delegate, home: Path) -> None:
    """C2: the mask ``onex hooks disable`` saves."""
    (home / ".omnibase").mkdir()
    (home / ".omnibase/.env").write_text("ONEX_HOOKS_MASK=0x0\n")
    assert _run(_payload()).stdout == ""
    assert delegate.calls == []


@pytest.mark.parametrize(
    "name", ["OMNICLAUDE_HOOKS_DISABLED", "PRE_TOOL_DELEGATION_DISABLED"]
)
def test_a_kill_switch_says_nothing(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """C3."""
    monkeypatch.setenv(name, "1")
    assert _run(_payload()).stdout == ""
    assert delegate.calls == []


def test_a_prompt_with_a_key_is_not_sent(delegate: _Delegate, tmp_path: Path) -> None:
    """C4."""
    key = "sk-ant-" + "a1" * 15
    assert _run(_payload(f"Explain what this key is for: {key}")).stdout == ""
    assert delegate.calls == []
    assert "sensitive" in _log(tmp_path)
    assert key not in _log(tmp_path)


def test_a_broken_gate_sends_nothing(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C5."""

    def boom(_self: object, _text: str) -> None:
        raise RuntimeError(_PROMPT)

    monkeypatch.setattr(SensitivityGate, "check", boom)
    assert _run(_payload()).stdout == ""
    assert delegate.calls == []
    assert "gate_error:RuntimeError" in _log(tmp_path)
    assert "mutex" not in _log(tmp_path)


def test_any_failure_is_silent(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C5, C6."""

    def boom(*_args: object) -> None:
        raise KeyError(_PROMPT)

    monkeypatch.setattr(handler_claude_hook.TaskClassifier, "is_delegatable", boom)
    assert _run(_payload()).stdout == ""
    assert delegate.calls == []
    assert "error:KeyError" in _log(tmp_path)
    assert "mutex" not in _log(tmp_path)


def test_an_unwritable_log_changes_nothing(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C6."""
    (tmp_path / "state").mkdir()
    (tmp_path / "state/hooks").write_text("a file where the folder goes")
    assert _ANSWER in _context(_run(_payload()))


@pytest.mark.parametrize(
    "stdin",
    ["", "not json", "[1]", '{"hook_event_name": "PreToolUse", "tool_name": "Task"}'],
)
def test_what_is_not_a_prompt_is_left_alone(delegate: _Delegate, stdin: str) -> None:
    """C6."""
    assert _run(stdin).stdout == ""
    assert delegate.calls == []


def test_a_run_past_the_limit_is_given_up(
    operating_limits_store: LimitsStore,
    delegate: _Delegate,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """C8."""
    delegate.delay = 5.0
    operating_limits_store.records["delegation_hook_limits"] = {
        "timeout_s": 0.2,
        "grace_s": 0.2,
    }
    started = time.monotonic()
    assert _run(_payload()).stdout == ""
    assert time.monotonic() - started < 4
    assert "time_limit" in _log(tmp_path)


def _sh(tmp_path: Path, path: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", "-c", _LINE],
        input=_payload(),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        cwd=tmp_path,
        env={"HOME": str(tmp_path / "home"), "PATH": path, **env},
    )


@pytest.mark.parametrize(
    "script",
    [
        None,
        "#!/bin/sh\necho \"Error: No such command 'delegation-hook'.\" >&2\nexit 2\n",
        "#!/bin/sh\necho half a line\necho Traceback >&2\nexit 1\n",
    ],
    ids=["missing", "too-old", "crashing"],
)
def test_the_hook_line_leaves_the_prompt_alone(
    tmp_path: Path, script: str | None
) -> None:
    """E1."""
    folder = tmp_path / "bin"
    folder.mkdir()
    if script:
        (folder / "onex").write_text(script)
        (folder / "onex").chmod(0o755)
    done = _sh(tmp_path, str(folder))
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_the_hook_line_runs_the_installed_onex(tmp_path: Path) -> None:
    """E2: the switch is off, so no model is needed; the history comes back."""
    state = tmp_path / "state"
    HandlerPromptDelegate._record("session-1", _PROMPT, _ANSWER, "Qwen", "run-9")
    # core no longer declares the launcher (OMN-25070); an installed onex is the module the
    # omninode-onex launcher names, run by this interpreter.
    folder = tmp_path / "installed"
    folder.mkdir()
    launcher = folder / "onex"
    launcher.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -m omnibase_core.cli.cli_commands "$@"\n'
    )
    launcher.chmod(0o755)
    done = _sh(
        tmp_path,
        f"{folder}{os.pathsep}/usr/bin{os.pathsep}/bin",
        ONEX_STATE_DIR=str(state),
        ONEX_HOOKS_MASK="0",
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert _ANSWER in json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize(
    "text",
    [
        "sk-ant-" + "a1" * 15,
        "sk-proj-" + "b2" * 15,
        "AIza" + "c" * 35,
        "ghs_" + "d4" * 20,
        "github_pat_" + "e5" * 15,
        "鍵sk-" + "f6" * 15,
    ],
    ids=["anthropic", "project", "google", "app-token", "fine-grained", "beside-cjk"],
)
def test_the_gate_flags_what_the_hook_gate_flagged(text: str) -> None:
    """G1."""
    assert SensitivityGate().check(text).is_sensitive


def test_the_gate_passes_a_name_that_only_looks_like_a_key() -> None:
    """G1."""
    assert not SensitivityGate().check("rename sk-add-user-profile-page").is_sensitive


def _unseen() -> None:
    """Queue one delegated exchange Claude has not been told about."""
    HandlerPromptDelegate._record("session-1", _PROMPT, _ANSWER, "Qwen", "run-9")


def test_a_broken_gate_leaves_unseen_history_unread(
    delegate: _Delegate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C5: nothing is said, nothing is classified, the history waits."""
    _unseen()
    classified: list[str] = []

    def boom(_self: object, _text: str) -> None:
        raise RuntimeError("no gate")

    monkeypatch.setattr(SensitivityGate, "check", boom)
    monkeypatch.setattr(
        handler_claude_hook.TaskClassifier,
        "is_delegatable",
        lambda _self, text: classified.append(text),
    )
    assert _run(_payload()).stdout == ""
    assert classified == []
    assert delegate.calls == []
    assert _ANSWER in HandlerPromptDelegate.drain_history("session-1")[0]


def test_a_timed_out_delegation_leaves_unseen_history_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C8: the delegation's own limit."""
    _unseen()
    monkeypatch.setattr(
        HandlerDelegateCli,
        "run",
        lambda *_args: ModelDelegateCliRun(state=EnumDelegateCliState.TIMED_OUT),
    )
    assert _run(_payload()).stdout == ""
    assert "timed_out" in _log(tmp_path)
    assert _ANSWER in HandlerPromptDelegate.drain_history("session-1")[0]


def test_an_input_left_open_is_given_up(tmp_path: Path) -> None:
    """C8: the limit covers reading the event."""
    code = (
        "from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook as c\n"
        "from omnimarket.models.model_operating_limits import ModelDelegationHookLimits\n"
        "c.read_limits = lambda *_: ModelDelegationHookLimits(timeout_s=0.1, grace_s=0.5)\n"
        "c.delegation_hook_command()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert process.stdin
    assert process.stdout
    assert process.stderr
    try:
        process.stdin.write(b'{"hook_event_name": "UserPromptSubmit"')
        process.stdin.flush()
        assert process.wait(timeout=20) == 0  # the pipe is still open
        assert (process.stdout.read(), process.stderr.read()) == (b"", b"")
    finally:
        process.kill()
        process.stdin.close()
        process.wait()
    assert "time_limit" in _log(tmp_path)


def _delivered(session: str = "session-1") -> list[str]:
    """Every context handed over, and acknowledged, until nothing is pending."""
    batches: list[str] = []
    while len(batches) < 10:
        output, receipt = HandlerPromptDelegate.drain_history(session)
        if not output:
            return batches
        batches.append(json.loads(output)["hookSpecificOutput"]["additionalContext"])
        assert receipt is not None
        assert HandlerPromptDelegate.acknowledge(receipt)
    raise AssertionError("the pending history never empties")


@pytest.mark.parametrize(
    "longest",
    [OUTPUT_BORDER // 6, OUTPUT_BORDER - 1000],
    ids=["many", "one-near-the-border"],
)
def test_exchanges_over_the_limit_wait_for_the_next_prompt(longest: int) -> None:
    """OMN-26620 AC102: a merged history can be longer than one delivery."""
    shorter = OUTPUT_BORDER // 6
    entries = [
        {"run_id": f"run-{i}", "model": "m", "prompt": "p", "answer": "x" * shorter}
        for i in range(6)
    ]
    entries[-1]["answer"] = "y" * longest
    path = HandlerPromptDelegate._history_file("session-1")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(entries))
    batches = _delivered()
    assert all(0 < len(batch) <= OUTPUT_BORDER for batch in batches)
    assert len(batches) > 1
    told = "".join(batches)
    assert told.count("x" * shorter) == 5
    assert told.count("y" * longest) == 1
    assert "run run-0)" in batches[0]  # the oldest goes first


@pytest.mark.parametrize("bad", ["a string", None, 7, ["x"]])
def test_a_damaged_file_is_never_written_over(bad: object) -> None:
    """OMN-28671: a damaged or foreign file is not an empty one."""
    path = HandlerPromptDelegate._history_file("session-1")
    path.parent.mkdir(parents=True)
    good = {"run_id": "run-1", "model": "m", "prompt": "p", "answer": _ANSWER}
    path.write_text(json.dumps([bad, good, bad]))
    before = path.read_text()
    assert not HandlerPromptDelegate._record(
        "session-1", "q", "later answer", "m", "run-2"
    )
    assert _delivered() == []
    assert path.read_text() == before
