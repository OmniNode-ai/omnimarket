# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The usual sentences of the ticket form are read as a test run; words that ask for more are not (OMN-28336)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifier,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    EnumCloserVerdict,
    EnumFalsifierKind,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    run_closer,
)

pytestmark = pytest.mark.unit

_PREFIX = "uv run pytest tests/test_one.py -q "


def _parse(words: str) -> Any:
    return parse_falsifier("AC1", _PREFIX + words)


# ── A) form_sentence_read ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "words",
    [
        "fails at the merge base and passes on the change",
        "fails without the change",
        "fails at origin/dev and passes on the branch",
        "red on dev and green on the branch",
        "fails at the merge base, where the node does not exist",
        "goes red when the check is removed",
        "(fails at the merge base)",
    ],
)
def test_form_sentence_read(words: str) -> None:
    result = _parse(words)
    assert result.kind is EnumFalsifierKind.TEST_RUN


def test_form_sentence_read_run_closer(tmp_path: Path) -> None:
    falsifier = "fails at the merge base and passes on the change"
    outcome = run_closer(
        Linear(one_criterion(_PREFIX + falsifier)),
        passing(),
        tmp_path,
    )
    assert outcome.action is EnumCloserAction.SET_DONE
    assert outcome.state_set == "Done"


# ── B) form_sentence_refused ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("short", "extra"),
    [
        (
            "fails at the merge base where the module is absent",
            ", including a case for an unknown key",
        ),
        (
            "fails at the merge base where the module is absent",
            " (one run per rule)",
        ),
        (
            "fails at the merge base where the module is absent",
            "; one more case per rule",
        ),
        (
            "fails at the merge base where the module is absent",
            " plus a second case",
        ),
        (
            "fails at the merge base where the module is absent",
            " also for an unknown key",
        ),
        (
            "fails at the merge base where the module is absent",
            ", with a planted case",
        ),
        (
            "fails at the merge base where the module is absent",
            " and a second case",
        ),
        (
            "fails at the merge base where the module is absent",
            " on a lab host",
        ),
        (
            "fails without the change",
            ", then run on a lab host",
        ),
        (
            "fails without the change",
            " and the report lists the count",
        ),
    ],
)
def test_form_sentence_refused(short: str, extra: str) -> None:
    assert _parse(short).kind is EnumFalsifierKind.TEST_RUN
    assert _parse(short + extra).kind is not EnumFalsifierKind.TEST_RUN


@pytest.mark.parametrize(
    "words",
    [
        "where the row is absent",
        "fails at the merge baseline",
        "fails at origin/devwhere the row is absent",
    ],
)
def test_form_sentence_refused_not_test_run(words: str) -> None:
    assert _parse(words).kind is not EnumFalsifierKind.TEST_RUN


# ── C) form_sentence_repository ───────────────────────────────────────


def test_form_sentence_repository_reads_repo_name() -> None:
    result = _parse("fails without the change in omni-made-up")
    assert result.repository == "omni-made-up"


def test_form_sentence_repository_reads_the_repo_name() -> None:
    result = _parse("fails without the change in the omnimarket repository")
    assert result.repository == "omnimarket"


@pytest.mark.parametrize(
    ("named", "elsewhere"),
    [
        ("in the omni-made-up repository", "omnimarket"),
        ("in omnimarket", "omni-made-up"),
        ("(in the omni-made-up repo)", "omnimarket"),
    ],
)
def test_form_sentence_repository_only_that_repository_answers(
    tmp_path: Path, named: str, elsewhere: str
) -> None:
    falsifier = f"{_PREFIX}fails without the change {named}"
    repository = _parse(f"fails without the change {named}").repository

    def run(ran_in: str, state_dir: Path) -> Any:
        state = passing()
        state["contract_repository"] = f"OmniNode-ai/{ran_in}"
        state_dir.mkdir()
        return run_closer(Linear(one_criterion(falsifier)), state, state_dir)

    left = run(elsewhere, tmp_path / "elsewhere")
    assert left.verdict is EnumCloserVerdict.LEAVE
    assert any(m.startswith("AC1 is open:") for m in left.missing)
    there = run(repository, tmp_path / "there")
    assert there.action is EnumCloserAction.SET_DONE, there.missing
