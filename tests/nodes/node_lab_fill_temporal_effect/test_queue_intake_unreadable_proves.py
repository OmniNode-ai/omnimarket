# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ``proves:`` line the intake cannot read is quoted with the form, and ``queue-check`` reads a file and stores nothing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    intake_problems,
)

pytestmark = pytest.mark.unit

QUOTE = (
    "ticket-criteria: OMN-1\n"
    "> AC1: the door refuses an unsited row -- falsifier: pytest -k door"
)
FIX_SITE = "fix-site: pkg@dev:src/pkg/mod.py"
FORM = "only labels follow the colon"


def _verdict(*lines: str) -> str:
    (only,) = intake_problems("OMN-1", "-", "\n".join((FIX_SITE, QUOTE, *lines)))
    return only


def test_a_line_with_no_proves_says_it_carries_none() -> None:
    said = _verdict()
    assert "it carries no `proves:` line and no `appends-criterion:` line" in said
    assert "could not be read" not in said


@pytest.mark.parametrize(
    "written",
    [
        "proves: the door refuses an unsited row",
        "proves: AC1 the door refuses",
        "  - Proves: AC1 (the door)",
        "proves:",
    ],
)
def test_an_unreadable_proves_line_is_quoted_with_the_form(written: str) -> None:
    said = _verdict(written)
    assert f"`{written.strip()}` could not be read" in said
    assert FORM in said
    assert "`proves: AC1, AC2`" in said
    assert "it carries no `proves:` line" not in said


def test_every_unreadable_line_is_quoted() -> None:
    said = _verdict("proves: the first", "proves: the second")
    assert "`proves: the first`" in said
    assert "`proves: the second`" in said


def test_a_fenced_or_quoted_example_is_not_quoted_as_the_line() -> None:
    said = _verdict("```", "proves: some words", "```", "> proves: more words")
    assert "it carries no `proves:` line" in said


def _check(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    # No store and an empty environment: a verb that opened the live store would fail here.
    return fill.run_verb(parser.parse_args(argv), environ={})


def _line(lane: str, proves: str) -> str:
    brief = "\\n".join(
        [FIX_SITE, *QUOTE.splitlines(), proves, "Read at: 2026-12-15T21:00:00Z"]
    )
    return "\t".join((lane, "OMN-1", "pkg", "lab", "-", brief, "sonnet"))


def test_queue_check_names_each_refused_line_and_needs_no_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "queue.tsv"
    source.write_text(
        _line("q-fitted-0001c", "proves: AC1")
        + "\n"
        + _line("q-words-0001c", "proves: the door refuses")
        + "\n",
        encoding="utf-8",
    )
    assert _check(["queue-check", "--file", str(source)]) == fill.EXIT_LINE_REFUSED
    out, err = capsys.readouterr()
    answer = json.loads(out)
    assert answer["passed_names"] == ["q-fitted-0001c"]
    assert answer["refused_names"] == ["q-words-0001c"]
    assert "`proves: the door refuses` could not be read" in err
    assert [each.name for each in tmp_path.iterdir()] == ["queue.tsv"]


def test_queue_check_passes_a_clean_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "queue.tsv"
    source.write_text(_line("q-fitted-0001c", "proves: AC1") + "\n", encoding="utf-8")
    assert _check(["queue-check", "--file", str(source)]) == 0
    assert json.loads(capsys.readouterr().out)["refused"] == []
