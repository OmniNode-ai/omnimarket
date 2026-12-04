# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every prompt the hook sees writes one routing row (OMN-23413 AC53).

Failure modes, each caught below:

  L1  the handler decides a route but writes no row, so misroutes cannot be
      counted (today, before the wiring).
  L2  a row carries the prompt or the session id in clear.
  L3  a row's route, reason or rule does not match the decision the handler
      made, so the counts mislead.
  L4  a delegated prompt that comes back to Claude (declined, or no answer)
      is logged as answered, so it is never a misroute candidate.
  L5  a store that cannot be written breaks the prompt: the hook must still
      answer or pass the prompt to Claude, print nothing to stdout but its
      answer, and keep the delegated additionalContext whole. Any error, not
      only a disk or SQLite one: a lone surrogate cannot be encoded (review
      round 1, I3).
  L6  a paused or sensitive prompt is classified anyway, so its row names a
      classifier rule, or names not_self_contained instead of paused or
      sensitive (review round 1, I4).
  L7  a quality gate vetoes the delegated answer and the row keeps no model or
      run id, so the misroute cannot be traced (review round 1, B4).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_core.cli.cli_commands import cli as onex

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers import (
    handler_prompt_delegate,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    write_switches,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    DECLINE_TOKEN,
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelDelegationSwitches,
    ModelPromptDelegateRequest,
    ModelPromptDelegateResult,
)
from omnimarket.nodes.node_hook_delegate_effect.routing_log import routing_counts
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit

_SESSION = "session-ac53-private-4417"


class _Cli:
    """Replies in turn; ``None`` is a run that never finishes."""

    def __init__(self, *replies: str | None) -> None:
        self.replies = list(replies)
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        reply = self.replies[self.calls]
        self.calls += 1
        if reply is None:
            return ModelDelegateCliRun(state=EnumDelegateCliState.TIMED_OUT)
        doc = {
            "run_id": f"run-{self.calls}",
            "result": {"response": reply, "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(doc)
        )


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


class _Ran:
    """Returns one CLI run as given."""

    def __init__(self, ran: ModelDelegateCliRun) -> None:
        self.ran = ran
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        return self.ran


def _result(
    cli: _Cli | _Ran, prompt: str, *, sensitive: bool = False
) -> ModelPromptDelegateResult:
    request = ModelPromptDelegateRequest(
        prompt=prompt, session_id=_SESSION, sensitive=sensitive
    )
    return build_prompt_handler(cli).handle(request)


def _send(cli: _Cli, prompt: str) -> EnumPromptDelegateOutcome:
    return _result(cli, prompt).outcome


def _context(result: ModelPromptDelegateResult) -> str:
    output = json.loads(result.hook_output)
    return str(output["hookSpecificOutput"]["additionalContext"])


def _rows(store: Path) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(store)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM hook_routing_decisions ORDER BY recorded_at, rowid"
        ).fetchall()


_FOUR = [
    # (prompt, route, reason_code, rule, outcome)
    (
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
        "delegated",
        "self_contained",
        "carries_material",
        "answered",
    ),
    (
        'Translate "a tuple is an ordered sequence that cannot change" into French',
        "delegated",
        "self_contained",
        "carries_material",
        "declined",
    ),
    (
        "what does src/omnimarket/cli.py do?",
        "claude",
        "not_self_contained",
        "names_path",
        None,
    ),
    ("continue", "claude", "control", "control_word", None),
]


def test_four_prompts_write_four_private_rows(routing_store: Path) -> None:
    """L1, L2, L3, L4 (AC53's evidence)."""
    cli = _Cli("A mutex has an owner; a semaphore counts.", f"{DECLINE_TOKEN}: unsure")
    for prompt, *_ in _FOUR:
        _send(cli, prompt)
    assert cli.calls == 2
    # The terminal projection retains cleartext for grading in the same file.
    SqliteDatabaseAdapter(routing_store).upsert(
        "delegation_events",
        "correlation_id",
        {
            "correlation_id": "ac53-terminal",
            "prompt_text": _FOUR[0][0],
            "session_id": _SESSION,
        },
    )
    rows = _rows(routing_store)
    assert len(rows) == 4
    exported = CliRunner().invoke(
        onex, ["delegation", "log", "--json"], env={"ONEX_CLI_SHOW_ALL_COMMANDS": "1"}
    )
    assert exported.exit_code == 0, exported.output
    # Decode JSON escapes before searching. Search all rows, including text
    # copied into a different decision's fields.
    fields = [str(value) for row in rows for value in row]
    fields.append(json.dumps(json.loads(exported.output), ensure_ascii=False))
    for private in (_SESSION, *(prompt for prompt, *_ in _FOUR)):
        assert all(private not in field for field in fields)
    for row, (prompt, route, reason, rule, outcome) in zip(rows, _FOUR, strict=True):
        assert (row["route"], row["reason_code"], row["rule"], row["outcome"]) == (
            route,
            reason,
            rule,
            outcome,
        )
        assert row["prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
        assert row["prompt_length"] == len(prompt)
        assert row["session_sha256"] == hashlib.sha256(_SESSION.encode()).hexdigest()
        if route == "delegated":
            assert row["model"] == "Qwen3.8-27B"
            assert row["run_id"]
        else:
            assert row["model"] is None
            assert row["run_id"] is None
    counts = json.loads(exported.output)
    assert counts["by_route"] == {"delegated": 2, "claude": 2}
    assert counts["by_outcome"] == {"answered": 1, "declined": 1}
    # R2-N2: the decline is the one misroute candidate, and each row counts
    # under the rule that decided it.
    assert counts["misroute_candidates"] == 1
    assert counts["by_rule"] == dict(Counter(rule for _, _, _, rule, _ in _FOUR))


@pytest.mark.parametrize(
    "reply",
    [
        "I can't access your machine to run that check.",
        "Sorry, I'm unable to access your repository from here.",
    ],
)
def test_a_prose_refusal_is_returned_to_claude_not_declined(
    reply: str, routing_store: Path
) -> None:
    """R2-N2, spec AC53: a run the AC46 / AC46b checks return comes back as
    returned_to_claude. Only the model's decline token logs declined."""
    cli = _Cli(reply)
    result = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.DECLINED
    (row,) = _rows(routing_store)
    assert (row["route"], row["outcome"], row["model"], row["run_id"]) == (
        "delegated",
        "returned_to_claude",
        "Qwen3.8-27B",
        "run-1",
    )
    counts = routing_counts()
    assert counts["by_outcome"] == {"returned_to_claude": 1}
    assert counts["misroute_candidates"] == 1


def test_cli_exports_only_public_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """An internal diagnostic on the reader result must not become CLI output."""
    from omnimarket.nodes.node_hook_delegate_effect import routing_log

    public_counts = routing_counts()
    internal = {
        **public_counts,
        "diagnostic": {"session_id": _SESSION, "prompt": _FOUR[0][0]},
    }
    monkeypatch.setattr(routing_log, "routing_counts", lambda: internal)
    result = CliRunner().invoke(
        onex, ["delegation", "log", "--json"], env={"ONEX_CLI_SHOW_ALL_COMMANDS": "1"}
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == public_counts


def test_a_delegation_that_never_answers_is_a_misroute_candidate(
    routing_store: Path,
) -> None:
    """L4: no answer sends the prompt back to Claude."""
    outcome = _send(
        _Cli(None),
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert outcome is EnumPromptDelegateOutcome.NOT_ANSWERED
    (row,) = _rows(routing_store)
    assert (row["route"], row["outcome"]) == ("delegated", "returned_to_claude")
    assert routing_counts()["misroute_candidates"] == 1


def test_a_store_that_cannot_be_written_never_breaks_the_prompt(
    routing_store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """L5: the store path is a directory, so every write fails, and says so."""
    routing_store.mkdir()
    cli = _Cli("A mutex has an owner; a semaphore counts.")
    answered = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert answered.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert "A mutex has an owner; a semaphore counts." in _context(answered)
    assert _send(cli, "continue") is EnumPromptDelegateOutcome.CONTROL
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("onex: routing log not written:") == 2


@pytest.mark.parametrize(
    "error",
    [ValueError("pricing manifest unreadable"), RuntimeError("anything else")],
    ids=["value_error", "runtime_error"],
)
def test_any_error_from_the_routing_write_never_breaks_the_prompt(
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """L5: not only a disk or SQLite error."""

    def _raise(**_: object) -> None:
        raise error

    monkeypatch.setattr(handler_prompt_delegate, "record_routing_decision", _raise)
    cli = _Cli("A mutex has an owner; a semaphore counts.")
    answered = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert answered.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert "A mutex has an owner; a semaphore counts." in _context(answered)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"onex: routing log not written: {error}" in captured.err


def test_a_lone_surrogate_in_the_prompt_never_breaks_it(
    routing_store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """L5, R2-I3: JSON may carry a lone surrogate. The prompt stays with
    Claude, its row is still written (hashed with surrogatepass), and
    nothing is printed."""
    cli = _Cli()
    result = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits. \ud800",
    )
    assert result.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    assert cli.calls == 0
    (row,) = _rows(routing_store)
    assert (row["route"], row["rule"]) == ("claude", "not_english")
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain what this code does:\n```python\nx = '\ud800'\n```",
        'Rewrite this sentence: "hello world \ud800"',
    ],
    ids=["in_a_code_fence", "in_quotes"],
)
def test_a_lone_surrogate_anywhere_keeps_the_prompt(
    prompt: str, routing_store: Path
) -> None:
    """R2-I3: the check runs on the whole prompt before route(), so a fence
    or a quotation cannot carry a lone surrogate to the model."""
    cli = _Cli("never sent")
    result = _result(cli, prompt)
    assert result.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    assert cli.calls == 0
    (row,) = _rows(routing_store)
    assert (row["route"], row["rule"]) == ("claude", "not_english")


def test_a_lone_surrogate_in_the_session_id_never_breaks_the_prompt(
    routing_store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R2-I3: the session id is hashed for the history file and the row
    with surrogatepass, so an answered prompt keeps its history and row."""
    cli = _Cli("A mutex has an owner; a semaphore counts.")
    request = ModelPromptDelegateRequest(
        prompt="Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
        session_id="session-\udc80",
    )
    result = build_prompt_handler(cli).handle(request)
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    (row,) = _rows(routing_store)
    assert (row["route"], row["outcome"]) == ("delegated", "answered")
    assert capsys.readouterr().err == ""


class _BrokenStderr:
    def write(self, text: str) -> int:
        raise BrokenPipeError("broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError("broken pipe")


def test_a_broken_stderr_never_breaks_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2-I3: when the row cannot be written and stderr is gone too, the
    warning is dropped and the prompt still gets its answer."""
    from omnimarket.nodes.node_hook_delegate_effect.handlers import (
        handler_prompt_delegate,
    )

    def refuse(**_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(handler_prompt_delegate, "record_routing_decision", refuse)
    monkeypatch.setattr(sys, "stderr", _BrokenStderr())
    cli = _Cli("A mutex has an owner; a semaphore counts.")
    result = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert "A mutex has an owner; a semaphore counts." in _context(result)


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
        "what does src/omnimarket/cli.py do?",
    ],
    ids=["self_contained", "must_stay"],
)
def test_a_paused_prompt_is_logged_paused_without_classifying_it(
    prompt: str, routing_store: Path
) -> None:
    """L6: the pause switch is read before the classifier."""
    write_switches(ModelDelegationSwitches(prompts=False, subagents=True))
    cli = _Cli()
    assert _send(cli, prompt) is EnumPromptDelegateOutcome.PAUSED
    assert cli.calls == 0
    (row,) = _rows(routing_store)
    assert (row["route"], row["reason_code"], row["rule"]) == (
        "claude",
        "paused",
        "paused",
    )


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
        "what does src/omnimarket/cli.py do?",
    ],
    ids=["self_contained", "must_stay"],
)
def test_a_sensitive_prompt_is_logged_sensitive_without_classifying_it(
    prompt: str, routing_store: Path
) -> None:
    """L6: the sensitive flag is read before the classifier."""
    cli = _Cli()
    assert (
        _result(cli, prompt, sensitive=True).outcome
        is EnumPromptDelegateOutcome.SENSITIVE
    )
    assert cli.calls == 0
    (row,) = _rows(routing_store)
    assert (row["route"], row["reason_code"], row["rule"]) == (
        "claude",
        "sensitive",
        "sensitive",
    )


_VETOED = {
    "run_id": "run-vetoed-7",
    "status": "failed",
    "receipt": {
        "run_id": "run-vetoed-7",
        "status": "failed",
        "result": {
            "status": "failed",
            "quality_gate_passed": False,
            "response": "I cannot verify the URLs.",
            "attempts": [{"model_id": "Qwen3.8-27B", "status": "vetoed"}],
        },
    },
}


@pytest.mark.parametrize("exit_code", [1, 0], ids=["exit_1", "exit_0"])
def test_a_vetoed_delegation_keeps_its_model_and_run_id(
    exit_code: int, routing_store: Path
) -> None:
    """L7: AC46 / AC46b vetoes come back to Claude, traceable."""
    cli = _Ran(
        ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=exit_code,
            stdout=json.dumps(_VETOED),
        )
    )
    result = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.NOT_ANSWERED
    (row,) = _rows(routing_store)
    assert (row["route"], row["outcome"], row["model"], row["run_id"]) == (
        "delegated",
        "returned_to_claude",
        "Qwen3.8-27B",
        "run-vetoed-7",
    )


# R2-I2. `onex delegate --json` prints `receipt.model_dump_json()`, one line
# (omnibase_infra cli/cli_delegate.py `_render_receipt_for_person`). The
# delegation terminal is the result itself (result_model ModelDelegateSkill...),
# or, on a runtime summary, result.terminal_payload, the payload of the
# envelope there, or result.handler_result (cli/delegate_human_output.py
# `_terminal_of`). Attempts name their model `model_id` only.
_ATTEMPTS = [
    {"model_id": "local-small", "status": "failed"},
    {"model_id": "Qwen3.8-27B", "status": "vetoed"},
    {"model_id": "", "status": "skipped"},
]
_TERMINAL = {
    "status": "failed",
    "model_name": "",
    "response": "I cannot verify the URLs.",
    "quality_gate_passed": False,
    "attempts": _ATTEMPTS,
}
_SKILL = "ModelDelegateSkillResponse"
_SUMMARY = "ModelReceiptRuntimeSummary"


def _receipt(result_model: str, result: dict[str, object]) -> dict[str, object]:
    return {
        "run_id": "run-r2-i2",
        "status": "failed",
        "exit_code": 1,
        "result_model": result_model,
        "result": result,
    }


_RECEIPTS = {
    "empty_model_name_last_attempt": json.dumps(_receipt(_SKILL, _TERMINAL)),
    "runtime_terminal_payload": json.dumps(
        _receipt(_SUMMARY, {"workflow": "delegate", "terminal_payload": _TERMINAL})
    ),
    "dispatched_envelope_payload": json.dumps(
        _receipt(
            _SUMMARY,
            {
                "workflow": "delegate",
                "terminal_payload": {
                    "envelope_id": "8f3000b4-8a48-4b4e-baa5-3050211095a7",
                    "payload": _TERMINAL,
                },
            },
        )
    ),
    "runtime_handler_result": json.dumps(
        _receipt(_SUMMARY, {"workflow": "delegate", "handler_result": _TERMINAL})
    ),
    "a_later_json_line_is_not_the_receipt": json.dumps(_receipt(_SKILL, _TERMINAL))
    + "\n"
    + json.dumps({"event": "done"}),
}


@pytest.mark.parametrize("stdout", list(_RECEIPTS.values()), ids=list(_RECEIPTS))
def test_a_returned_run_names_the_last_model_that_answered(
    stdout: str, routing_store: Path
) -> None:
    """R2-I2: empty names are skipped, the last attempt decides, and the
    terminal is found where the receipt writer puts it."""
    cli = _Ran(
        ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=1, stdout=stdout
        )
    )
    result = _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.NOT_ANSWERED
    (row,) = _rows(routing_store)
    assert (row["outcome"], row["model"], row["run_id"]) == (
        "returned_to_claude",
        "Qwen3.8-27B",
        "run-r2-i2",
    )


def test_a_run_id_that_is_not_a_string_is_not_recorded(routing_store: Path) -> None:
    """R2-I2: a malformed run_id is dropped, never stringified."""
    bad = {**_receipt(_SKILL, _TERMINAL), "run_id": {"nested": 1}}
    cli = _Ran(
        ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=1, stdout=json.dumps(bad)
        )
    )
    _result(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    (row,) = _rows(routing_store)
    assert (row["model"], row["run_id"]) == ("Qwen3.8-27B", None)


# R3-I1: read_decline and read_answer read the receipt the way read_run does.
# A JSON progress line after the receipt is not the receipt, and a run_id that
# is not a string is dropped, never stringified.
_DONE = json.dumps({"event": "done"})
_ANSWERED_DOC = {
    "run_id": "run-r3-i1",
    "result": {"response": "A mutex has one owner.", "model_name": "Qwen3.8-27B"},
}
_DECLINED_DOC = {
    "run_id": "run-r3-i1",
    "result": {"response": f"{DECLINE_TOKEN}: unsure", "model_name": "Qwen3.8-27B"},
}
_PROMPT_R3_I1 = "Explain this text: a mutex has a single owner, while a semaphore only counts available permits."


def _exited(stdout: str) -> _Ran:
    return _Ran(
        ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=stdout
        )
    )


def test_an_answer_before_a_progress_line_is_still_the_answer(
    routing_store: Path,
) -> None:
    """R3-I1: read_answer skips a trailing JSON line that is not the receipt."""
    result = _result(_exited(json.dumps(_ANSWERED_DOC) + "\n" + _DONE), _PROMPT_R3_I1)
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    (row,) = _rows(routing_store)
    assert (row["outcome"], row["model"], row["run_id"]) == (
        "answered",
        "Qwen3.8-27B",
        "run-r3-i1",
    )


def test_a_decline_before_a_progress_line_is_still_a_decline(
    routing_store: Path,
) -> None:
    """R3-I1: read_decline skips a trailing JSON line that is not the receipt."""
    _result(_exited(json.dumps(_DECLINED_DOC) + "\n" + _DONE), _PROMPT_R3_I1)
    (row,) = _rows(routing_store)
    assert (row["outcome"], row["model"], row["run_id"]) == (
        "declined",
        "Qwen3.8-27B",
        "run-r3-i1",
    )


def test_a_declined_run_id_that_is_not_a_string_is_not_recorded(
    routing_store: Path,
) -> None:
    """R3-I1: read_decline uses _run_id_of, so {"nested": 1} is dropped."""
    bad = {**_DECLINED_DOC, "run_id": {"nested": 1}}
    _result(_exited(json.dumps(bad)), _PROMPT_R3_I1)
    (row,) = _rows(routing_store)
    assert (row["outcome"], row["model"], row["run_id"]) == (
        "declined",
        "Qwen3.8-27B",
        None,
    )
