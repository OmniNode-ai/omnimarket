# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A blocked or partial TERMINAL that names a credential states the command it ran."""

from __future__ import annotations

import pytest

from omnimarket.handlers import ledger_blocked_cell as blocked
from omnimarket.handlers import ledger_row_grammar as g

pytestmark = pytest.mark.unit
STAMP_ENV = "ONEX_LEDGER_REQUIRE_BLOCKED_CELL"
ROW_AT = "2026-12-16T10:00:00Z"
SIGNING = "the lane lacks the signing secret"


def terminal(*cells: str, text: str = SIGNING, outcome: str = "blocked") -> str:
    head = (
        f"{ROW_AT} | TERMINAL | lane=lane-a | ticket=OMN-20872 | friction=none "
        f"| delegation=na:test | outcome={outcome}"
    )
    joined = " | ".join(cells)
    return f"{head} | {joined} | {text}" if joined else f"{head} | {text}"


def blocked_refusals(line: str) -> list[str]:
    return [r for r in g.row_refusals(line) if "OMN-20872" in r]


def test_signing_secret_blocked_terminal_without_refused_by_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    reasons = blocked_refusals(terminal())
    assert reasons, g.row_refusals(terminal())
    assert "onex run-node node_branch_deploy_command_effect" in reasons[0]
    assert "lab kubectl wrapper" in reasons[0]


def test_partial_outcome_is_judged_like_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    assert blocked_refusals(terminal(outcome="partial"))


@pytest.mark.parametrize(
    "cells",
    [
        ("refused-by=kubectl-wrapper", "exit=403"),
        ("needs=operator:signing-secret",),
    ],
)
def test_a_stated_command_or_operator_need_is_accepted(
    monkeypatch: pytest.MonkeyPatch, cells: tuple[str, ...]
) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    assert blocked_refusals(terminal(*cells)) == []


def test_refused_by_without_exit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    assert blocked_refusals(terminal("refused-by=kubectl-wrapper"))


def test_rule_is_off_when_the_stamp_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(STAMP_ENV, raising=False)
    assert blocked_refusals(terminal()) == []


def test_a_row_before_the_stamp_stays_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STAMP_ENV, "2026-12-17T00:00:00Z")
    assert blocked_refusals(terminal()) == []


def test_done_and_non_credential_blocks_are_not_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    assert blocked_refusals(terminal(outcome="done")) == []
    assert blocked_refusals(terminal(text="the ticket is already merged")) == []


def test_credential_words_come_from_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    monkeypatch.setenv(blocked.WORDS_ENV, "pineapple")
    assert blocked_refusals(terminal()) == []
    assert blocked_refusals(terminal(text="the lane lacks a pineapple"))


def test_the_runner_unstated_class_row_stays_writable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    line = terminal("class=blocked-unstated", outcome="unknown", text="no blocker")
    assert blocked_refusals(line) == []


def test_new_cells_are_optional_in_the_printed_grammar() -> None:
    optional = g.GRAMMAR["TERMINAL"]["optional"]
    assert {"refused-by", "exit", "needs"} <= set(optional)


def test_key_value_cells_are_not_free_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STAMP_ENV, "1")
    assert (
        blocked_refusals(terminal("pr=omnimarket#1", text="the ticket is merged")) == []
    )
    assert blocked_refusals(terminal("blocker=signing", text="stopped"))
