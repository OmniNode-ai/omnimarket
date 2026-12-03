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
      answer or pass the prompt to Claude.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.models import (
    DECLINE_TOKEN,
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)
from omnimarket.nodes.node_hook_delegate_effect.routing_log import routing_counts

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


def _send(cli: _Cli, prompt: str) -> EnumPromptDelegateOutcome:
    request = ModelPromptDelegateRequest(prompt=prompt, session_id=_SESSION)
    return build_prompt_handler(cli).handle(request).outcome


def _rows(store: Path) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(store)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM hook_routing_decisions ORDER BY recorded_at, rowid"
        ).fetchall()


_FOUR = [
    # (prompt, route, reason_code, rule, outcome)
    (
        "Explain how a mutex differs from a semaphore",
        "delegated",
        "self_contained",
        "self_contained_ask",
        "answered",
    ),
    (
        "What is the difference between a list and a tuple in Python?",
        "delegated",
        "self_contained",
        "self_contained_question",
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
    rows = _rows(routing_store)
    assert len(rows) == 4
    contents = routing_store.read_bytes()
    assert _SESSION.encode() not in contents
    for row, (prompt, route, reason, rule, outcome) in zip(rows, _FOUR, strict=True):
        assert prompt.encode() not in contents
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
    counts = routing_counts()
    assert counts["by_route"] == {"delegated": 2, "claude": 2}
    assert counts["by_outcome"] == {"answered": 1, "declined": 1}


def test_a_delegation_that_never_answers_is_a_misroute_candidate(
    routing_store: Path,
) -> None:
    """L4: no answer sends the prompt back to Claude."""
    outcome = _send(_Cli(None), "Explain how a mutex differs from a semaphore")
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
    assert (
        _send(cli, "Explain how a mutex differs from a semaphore")
        is EnumPromptDelegateOutcome.ANSWERED
    )
    assert _send(cli, "continue") is EnumPromptDelegateOutcome.CONTROL
    assert capsys.readouterr().err.count("onex: routing log not written:") == 2
