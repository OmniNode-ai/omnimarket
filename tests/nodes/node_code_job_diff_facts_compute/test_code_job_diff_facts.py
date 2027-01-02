# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The paths of a code job's diff, and whether the diff is whole."""

from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_code_job_diff_facts_compute as node
from omnimarket.models.model_code_job_diff_facts import (
    DiffAnswer,
    DiffFacts,
)
from omnimarket.nodes.node_code_job_diff_facts_compute.handlers.handler_code_job_diff_facts_compute import (
    HandlerCodeJobDiffFactsCompute,
)

pytestmark = pytest.mark.unit


def _ask(
    tracked: tuple[str, ...] = (),
    added: tuple[str, ...] = (),
    *,
    complete: bool = True,
    omitted: bool = False,
) -> DiffAnswer:
    facts = DiffFacts(
        tracked_paths=tracked,
        added_paths=added,
        reads_complete=complete,
        bytes_omitted=omitted,
    )
    return HandlerCodeJobDiffFactsCompute().handle(facts)


def test_both_names_of_a_rename_and_an_added_file_stand_once_in_order() -> None:
    answer = _ask(("src/old.py", "src/new.py", "src/old.py"), ("a.txt", "src/new.py"))
    assert answer.changed_paths == ("a.txt", "src/new.py", "src/old.py")


def test_a_spelling_is_never_changed() -> None:
    names = (
        "B.py",
        "a b.py",
        "a\tb.py",
        "a\nb.py",
        "\u00e9.py",
        "e\u0301.py",
        " lead.py",
    )
    assert _ask(names).changed_paths == tuple(sorted(names))


@pytest.mark.parametrize(
    ("complete", "omitted", "truncated"),
    [
        (True, False, False),
        (False, False, True),
        (True, True, True),
        (False, True, True),
    ],
)
def test_a_diff_is_whole_only_when_every_read_is_whole_and_nothing_was_cut(
    complete: bool, omitted: bool, truncated: bool
) -> None:
    for tracked in ((), ("a.py",)):
        answer = _ask(tracked, complete=complete, omitted=omitted)
        assert answer == DiffAnswer(changed_paths=tracked, diff_truncated=truncated)


def test_the_contract_publishes_the_answer_on_the_declared_topic() -> None:
    path = Path(node.__file__).parent / "contract.yaml"
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.code-job-diff-facts-completed.v1"
    ]
    assert "diff_truncated" in contract["outputs"]
    assert _ask(complete=False).diff_truncated is True
