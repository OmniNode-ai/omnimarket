# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One reader names the cause of a failed job, the cell it came from, or says that it cannot tell (OMN-28587)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.error_normalizer import (
    ModelErrorClassNormalizeRequest,
    ModelErrorEvent,
    ModelErrorNormalizerFacts,
)
from omnimarket.nodes.node_error_class_normalize_compute.handlers.handler_error_class_normalize import (
    HandlerErrorClassNormalize,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    parse_rows,
    read_closing_cause,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_closing_cause import (
    EnumClosingCauseState,
)

_HEAD = "2026-12-30T01:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-1 | outcome=blocked"
_CAUSE = "lab placement refused the rerun with exit 75"
_OTHER = "the required check reads a stale head"


def _row(*cells: str) -> str:
    return " | ".join((_HEAD, *cells))


def _normaliser() -> Callable[[str], str]:
    """The lane result sweep's normaliser over its example configuration."""
    example = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_error_class_normalize_compute/overlay.example.yaml"
    )
    body = "\n".join(
        line
        for line in example.read_text(encoding="utf-8").splitlines()
        if not line.startswith("#")
    )
    facts = ModelErrorNormalizerFacts.model_validate(
        {"configuration": json.loads(body), "hosts": ["alpha-host", "beta-host"]}
    )
    handler = HandlerErrorClassNormalize()

    def normalise(text: str) -> str:
        event = ModelErrorEvent(source="lane", producer="closing-cause", text=text)
        return handler.handle(
            ModelErrorClassNormalizeRequest(event=event, facts=facts)
        ).template

    return normalise


@pytest.mark.parametrize(
    "normalise", [None, _normaliser()], ids=["plain", "normalised"]
)
def test_closing_cause_same_label_from_each_cell(
    normalise: Callable[[str], str] | None,
) -> None:
    rows = {
        "blocker": [
            _row(f"blocker={_CAUSE}; next: rerun the lint unit"),
            _row(f"blocker={_CAUSE}. Rerun it on another host."),
            _row(f"blocker={_CAUSE}, then rerun the lint unit"),
            _row(f"blocker={_CAUSE} — to unblock, wait for a slot"),
        ],
        "reason": [
            _row("blocker=", f"reason={_CAUSE}"),
            _row("blocker=none", f"reason={_CAUSE}."),
        ],
        "cause": [_row(f"cause={_CAUSE}")],
    }
    labels = set()
    for cell, lines in rows.items():
        for line in lines:
            reading = read_closing_cause(line, normalise)
            assert reading.state is EnumClosingCauseState.NAMED, line
            assert reading.source_cell == cell, line
            assert "rerun the lint" not in reading.label, line
            assert "wait for a slot" not in reading.label, line
            labels.add(reading.label)
    assert len(labels) == 1, labels


def test_closing_cause_same_label_from_each_cell_reaches_the_blocked_outcome() -> None:
    (row,) = parse_rows([_row("blocker=", f"reason={_CAUSE}")])
    assert row.cause is not None
    assert (row.cause.cause, row.cause.source_cell) == (_CAUSE, "reason")


@pytest.mark.parametrize(
    "normalise", [None, _normaliser()], ids=["plain", "normalised"]
)
def test_closing_cause_metadata_is_not_a_cause(
    normalise: Callable[[str], str] | None,
) -> None:
    plain = read_closing_cause(_row(f"blocker={_CAUSE}"), normalise)
    misleading = read_closing_cause(
        "2026-12-30T01:00:00Z | TERMINAL | lane=disk-full-fix | actor=ci-red-bot"
        " | host=out-of-memory | parent=merge-conflict | run=timeout | route=no-slot"
        f" | via=bus:refused | ticket=OMN-1 | outcome=failed | blocker={_CAUSE}"
        " | the free text says the disk is full",
        normalise,
    )
    assert (misleading.label, misleading.source_cell) == (plain.label, "blocker")
    for line in (
        _row(),
        "2026-12-30T01:00:00Z | TERMINAL | lane=disk-full | host=alpha-host | outcome=failed | the disk is full",
        _row("next=rerun the lint unit"),
        _row("left=the lint groups"),
        _row("reason=rerun the lint groups at the head"),
        _row("reason=Launching host must publish the staged draft"),
        _row("blocker=next: rerun the lint unit"),
        _row("reason=partial-unstated"),
        _row("blocker=none", "reason=blocked"),
    ):
        reading = read_closing_cause(line, normalise)
        assert reading.state is EnumClosingCauseState.CANNOT_TELL, line
        assert (reading.label, reading.source_cell, reading.repair_key) == ("", "", "")


@pytest.mark.parametrize(
    "normalise", [None, _normaliser()], ids=["plain", "normalised"]
)
def test_closing_cause_conflict_is_ambiguous(
    normalise: Callable[[str], str] | None,
) -> None:
    for cells in (
        (f"blocker={_CAUSE}", f"reason={_OTHER}"),
        (f"blocker={_OTHER}", f"reason={_CAUSE}"),
        (f"blocker={_CAUSE}", f"blocker={_OTHER}"),
        (f"blocker={_OTHER}", f"blocker={_CAUSE}"),
        (f"cause={_CAUSE}", f"blocker={_OTHER}"),
    ):
        reading = read_closing_cause(_row(*cells), normalise)
        assert reading.state is EnumClosingCauseState.AMBIGUOUS, cells
        assert (reading.label, reading.source_cell, reading.repair_key) == ("", "", "")
    for cells in (
        (f"blocker={_CAUSE}", f"reason={_CAUSE}."),
        (f"reason={_CAUSE}", f"blocker={_CAUSE}"),
        (f"blocker={_CAUSE}", f"blocker={_CAUSE}"),
    ):
        reading = read_closing_cause(_row(*cells), normalise)
        assert reading.state is EnumClosingCauseState.NAMED, cells
        assert reading.source_cell == "blocker", cells
        assert reading.repair_key, cells


def test_closing_cause_conflict_is_ambiguous_in_the_parsed_rows() -> None:
    (row,) = parse_rows([_row(f"blocker={_CAUSE}", f"blocker={_OTHER}")])
    assert row.cause is not None
    assert row.cause.state is EnumClosingCauseState.AMBIGUOUS
    assert row.at == datetime(2026, 12, 30, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "cause",
    [
        "fix guard answered owned",
        "commit hook overlay-pair-pre-push refused",
        "merge conflict in the contract",
        "build condition is violated by the agreed order",
    ],
)
def test_closing_cause_that_opens_with_a_word_that_is_also_a_verb_is_named(
    cause: str,
) -> None:
    assert read_closing_cause(_row(f"blocker={cause}")).cause == cause
