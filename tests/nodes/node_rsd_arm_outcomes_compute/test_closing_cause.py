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


@pytest.mark.parametrize(
    "cause",
    [
        "install request publish refused, overlay file not found",
        "rebase conflict in the contract",
        "read timed out after 30 s",
        "verify job red at the head with exit 1",
        "run 100 step 10 fails because the store identity is unset",
        "check reads a stale head",
    ],
)
def test_closing_cause_same_label_from_each_cell_keeps_a_cause_that_opens_with_a_verb(
    cause: str,
) -> None:
    for cell in ("blocker", "cause", "reason"):
        reading = read_closing_cause(_row(f"{cell}={cause}"))
        assert (reading.cause, reading.source_cell) == (cause, cell)


def test_closing_cause_conflict_is_ambiguous_when_the_second_opens_with_a_verb() -> (
    None
):
    reading = read_closing_cause(
        _row("blocker=lab placement refused", "reason=run 100 fails with exit 75")
    )
    assert reading.state is EnumClosingCauseState.AMBIGUOUS


@pytest.mark.parametrize(
    "step",
    [
        "flip the pull request ready and hand off after the other merges",
        "the operator places the runner group and gives the host a store identity",
        "It needs a rerun on another host",
        "the next lane should rerun it",
        "To clear it, rerun on another host",
        "The next step is to rerun the unit",
        "rerun lint at the head",
        "wait for a slot",
        "mark the draft ready",
    ],
)
def test_closing_cause_metadata_is_not_a_cause_and_neither_is_a_next_step(
    step: str,
) -> None:
    reading = read_closing_cause(_row(f"reason={step}"))
    assert reading.state is EnumClosingCauseState.CANNOT_TELL, reading


@pytest.mark.parametrize(
    "behind",
    [
        ". It needs a rerun on another host",
        "; the next lane should rerun it",
        ". To clear it, rerun on another host",
        "; The next step is to rerun the unit",
        " (next: rerun the unit)",
        " (next step: rerun the unit)",
        " (then rerun the unit)",
        " [next=rerun the unit]",
    ],
)
def test_closing_cause_same_label_from_each_cell_cuts_the_next_step_behind_it(
    behind: str,
) -> None:
    reading = read_closing_cause(_row(f"blocker={_CAUSE}{behind}"))
    assert (reading.cause, reading.label) == (_CAUSE, _CAUSE)


def test_closing_cause_conflict_is_ambiguous_only_when_the_words_differ() -> None:
    reading = read_closing_cause(
        _row(f"blocker={_CAUSE.capitalize()}", f"reason={_CAUSE}")
    )
    assert (reading.state, reading.label) == (EnumClosingCauseState.NAMED, _CAUSE)


def test_closing_cause_same_label_from_each_cell_after_normalising() -> None:
    row = _row(
        "blocker=the unit on alpha-host was refused",
        "reason=the unit on beta-host was refused",
    )
    assert read_closing_cause(row).state is EnumClosingCauseState.AMBIGUOUS
    reading = read_closing_cause(row, _normaliser())
    assert reading.state is EnumClosingCauseState.NAMED, reading
    assert reading.label == reading.repair_key != ""


def test_closing_cause_label_drops_punctuation_the_normaliser_leaves() -> None:
    reading = read_closing_cause(_row(f"blocker={_CAUSE}"), lambda text: f"{text}. ")
    assert reading.label == _CAUSE


@pytest.mark.parametrize(
    "step",
    [
        "run the lint groups, the last run failed",
        "run lint groups 1 and 2 at the head with a longer timeout",
        "rerun hand-off once the refused read is back",
        "install branch x, then read why it failed",
        "wait for the failed job",
        "update lock file",
        "rerun lint unit at head to see what failed",
        "install branch `omn-1-readers-unread` with `--isolated`",
        "Read",
    ],
)
def test_closing_cause_metadata_is_not_a_cause_when_a_next_step_mentions_a_failure(
    step: str,
) -> None:
    reading = read_closing_cause(_row(f"blocker={step}"))
    assert reading.state is EnumClosingCauseState.CANNOT_TELL, reading


@pytest.mark.parametrize(
    "cause",
    [
        "push to the branch refused (GH006)",
        "run 47623481590 holds the concurrency group",
        "start condition unmet: the other change has not merged",
    ],
)
def test_closing_cause_same_label_from_each_cell_keeps_a_cause_that_opens_with_a_noun(
    cause: str,
) -> None:
    assert read_closing_cause(_row(f"blocker={cause}")).cause == cause


@pytest.mark.parametrize(
    "step",
    [
        "push 88bae8852",
        "push head 88bae8852 to the branch",
        "push commit `88bae8852`, open the draft",
        "deploy sha 88bae8852 to the dev lane",
        "merge revision 88bae8852 and rebuild",
        "push branch 88bae8852 (draft)",
        "push 88bae8852.",
        "move lab dev to 1a2b3c4d5e",
        "bump lab dev to 1a2b3c4d5e",
        "push 88bae8852 from the worktree",
        "push 88bae8852 then open the draft",
        "bump the pin in the dev overlay to `1a2b3c4d5e` then redeploy",
        "switch lab dev to head 1a2b3c4d and rerun",
        "set dev lane to 1a2b3c4d",
        "change dev pin to 1a2b3c4d",
        "flip PR #2569 ready and hand off",
        "hand off #2646 after the release hold",
        "hand off PR #2465 to the landing controller",
        "hand over omnimarket#12",
        "hand off the PR",
        "hand off it",
        "check whether an omnimarket PR exists for the branch",
        "check if the branch moved",
    ],
)
def test_closing_cause_metadata_is_not_a_cause_when_a_next_step_names_a_commit_or_pr(
    step: str,
) -> None:
    reading = read_closing_cause(_row(f"reason={step}"))
    assert reading.state is EnumClosingCauseState.CANNOT_TELL, reading


@pytest.mark.parametrize(
    "cause",
    [
        "commit 61038a6ff is not pushed",
        "commit de03d0895f on omn-26025 is unpushed",
        "commit 88bae8852 from the old branch is unpushed",
        "commit 77194ce46 not pushed, the push guard refused",
        "push 88bae8852 was refused",
        "push 88bae8852: protected branch hook declined",
        "move lab dev to 1a2b3c4d refused",
        "push guard effaced the branch",
        "push effaced, the remote kept the old head",
        "hand-off not written",
        "check-release-identity refuses the version",
        "commit hook overlay-tests fails on the host",
    ],
)
def test_closing_cause_same_label_from_each_cell_keeps_a_cause_that_names_a_commit(
    cause: str,
) -> None:
    assert read_closing_cause(_row(f"blocker={cause}")).cause == cause


@pytest.mark.parametrize(
    "step",
    [
        "merge `dev` into the branch and push",
        "merge origin/dev, keep both import blocks",
        "push branch `omn-1-reader` from the worktree",
        "land one of the two drafts and close the other",
        "trigger one request per change",
        "repair AC1 and AC5",
        "repair points 1 and 2, then a second reading",
        "repair point 3",
        "fix line 454's schedule",
        "check who owns the head",
        "remove or rebind that check",
        "commit (hooks still running), push, open the draft",
        "commit, push, then hand off",
    ],
)
def test_closing_cause_metadata_is_not_a_cause_when_a_next_step_names_its_object(
    step: str,
) -> None:
    reading = read_closing_cause(_row(f"reason={step}"))
    assert reading.state is EnumClosingCauseState.CANNOT_TELL, reading


@pytest.mark.parametrize(
    "cause",
    [
        "push `88bae8852` was refused",
        "merge `dev` conflicts in the contract",
        "push hold on the repository",
        "commit (hooks still running) is not on the remote",
        "commit, then the push hook refused",
        "check `lint` is red at the head",
    ],
)
def test_closing_cause_same_label_from_each_cell_keeps_a_cause_that_names_an_object(
    cause: str,
) -> None:
    assert read_closing_cause(_row(f"blocker={cause}")).cause == cause
