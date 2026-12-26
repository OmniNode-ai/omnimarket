# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which ``onex delegate`` runs of the launcher stay in their own process (OMN-27099)."""

from __future__ import annotations

import os

import pytest

from omnimarket.handlers import run_progress, task_context
from omnimarket.handlers.delegate_in_this_process import DETACHED_IDS_ENV
from omnimarket.nodes.node_onex_sign_in_effect import launcher


@pytest.fixture(autouse=True)
def _nothing_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DETACHED_IDS_ENV, "")
    monkeypatch.delenv(DETACHED_IDS_ENV)
    monkeypatch.setattr(run_progress, "heard", lambda: False)
    monkeypatch.setattr(task_context, "given", task_context.TaskContext)


@pytest.mark.parametrize("flag", ["--json", "--result-only"])
def test_a_script_leaves_the_move_to_delegate(flag: str) -> None:
    launcher._keep_run_here(["delegate", "a task", flag])
    assert DETACHED_IDS_ENV not in os.environ


def test_a_run_that_says_something_stays() -> None:
    launcher._keep_run_here(["delegate", "a task"])
    assert len(os.environ[DETACHED_IDS_ENV].split(",")) == 2


def test_a_run_with_a_listener_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_progress, "heard", lambda: True)
    launcher._keep_run_here(["delegate", "a task", "--json"])
    assert DETACHED_IDS_ENV in os.environ


def test_a_run_with_a_text_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    given = task_context.TaskContext(texts=(task_context.Passage("a line"),))
    monkeypatch.setattr(task_context, "given", lambda: given)
    launcher._keep_run_here(["delegate", "a task", "--json"])
    assert DETACHED_IDS_ENV in os.environ


def test_another_command_is_told_nothing() -> None:
    launcher._keep_run_here(["models", "list"])
    assert DETACHED_IDS_ENV not in os.environ
