# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An "integrated:" requirement is answered only by a second worker's lab reading of its current text (OMN-28327).

Every closer case drives ``run_ticket`` over the production wiring with the real closeout decision node. The
readings are recorded sample rows, as a snapshot topic would hold them.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_sprint_closer_effect.models import ModelTicketOutcome
from omnimarket.occ_contract_pin import contract_pin_hashes
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    TICKET,
    Linear,
    World,
    _git,
    assert_done,
    assert_held,
    declare_authorship,
    stored_rows,
    watcher_pr,
    work_record,
)

pytestmark = pytest.mark.unit

TEST_LINE = "- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py -q\n"
INTEGRATED_LINE = (
    "- [ ] AC2: integrated: on a lab host the change runs -- falsifier: "
    "uv run pytest tests/test_one.py -q\n"
)
DESCRIPTION = f"## Acceptance criteria\n\n{TEST_LINE}{INTEGRATED_LINE}"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def at(hours: float) -> str:
    """A time after the fixture's merge commit, which is made now."""
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


def reading(world: World, **changed: Any) -> dict[str, Any]:
    """A recorded sample reading of AC2 that the closer accepts."""
    return {
        "ticket_id": TICKET,
        "label": "AC2",
        "criterion_hash": contract_pin_hashes(DESCRIPTION)["AC2"],
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": world.sha}],
        "running_path": "node_sprint_closer_effect",
        "running_line": "run 1 ended status=ok rows=3",
        "command": "onex run node_sprint_closer_effect",
        "expected": {"comparison": "contains", "value": "status=ok"},
        "control_command": "onex run node_sprint_closer_effect --stopped",
        "control_line": "run 1 ended status=failed",
        "read_at": at(2),
        "reader_lane": "reader-lane",
        "reader_run": "run-reader",
        "reader_started_at": at(1),
        **changed,
    }


def rows(*readings: dict[str, Any]) -> list[bytes]:
    return stored_rows(readings)


def run(
    world: World,
    publications: Sequence[bytes] | None,
    *,
    description: str = DESCRIPTION,
    broken: bool = False,
) -> tuple[ModelTicketOutcome, Linear]:
    linear = Linear(description)
    sources = world.sources(linear)

    def read() -> Sequence[bytes]:
        if broken:
            raise ConnectionError("broker refused")
        return publications or []

    if publications is not None or broken:
        sources.criterion_readings = read
    sources.work_record = work_record
    declare_authorship(world, sources)
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        ModelSprintCloserPlan,
    )

    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=("Owner",),
        actor="test (none)",
        dry_run=False,
    )
    return sources.run_ticket(plan, TICKET), linear


def owed(outcome: ModelTicketOutcome) -> list[tuple[str, str, str, tuple[str, ...]]]:
    return [
        (o.ticket_id, o.label, o.criterion_hash, tuple(o.repositories))
        for o in outcome.readings_owed
    ]


def test_lab_reading_answers_the_integrated_requirement(world: World) -> None:
    outcome, linear = run(world, rows(reading(world)))
    assert_done(outcome, linear)
    assert owed(outcome) == []


def test_lab_reading_answers_after_the_box_is_ticked(world: World) -> None:
    ticked = DESCRIPTION.replace("- [ ] AC2", "- [x] AC2")
    outcome, linear = run(world, rows(reading(world)), description=ticked)
    assert_done(outcome, linear)


def test_lab_reading_answers_needs_no_bound_check_and_newest_wins(
    world: World,
) -> None:
    older = reading(world, verdict="not_met", read_at=at(1.5))
    outcome, linear = run(world, rows(reading(world), older))
    assert_done(outcome, linear)


def test_lab_reading_held_a_passing_test_does_not_answer_it(world: World) -> None:
    # The integrated line's own falsifier is the test the bound check runs and passes.
    outcome, linear = run(world, rows())
    assert_held(outcome, linear, "AC2 is open", "no lab reading")


def _advance(world: World) -> str:
    """A second merged change of the ticket; returns the commit before it."""
    before = world.sha
    _git(
        world.clone,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        f"fix({TICKET}): the rest (#8)",
    )
    world.sha = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", world.sha)
    world.watcher(
        watcher_pr(7, "MERGED", f"fix({TICKET}): the work"),
        watcher_pr(8, "MERGED", f"fix({TICKET}): the rest"),
    )
    return before


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({"label": "AC9"}, "no lab reading of this requirement"),
        ({"ticket_id": "OMN-2"}, "no lab reading of this requirement"),
        ({"criterion_hash": "0" * 64}, "reading is of an older text"),
        ({"verdict": "not_met"}, "reading's verdict is not met"),
        ({"verdict": "could_not_read"}, "reader could not read it"),
        (
            {"revisions": [{"repository": "omnibase_core", "commit": "a" * 40}]},
            "names no revision of omnimarket",
        ),
        (
            {"revisions": [{"repository": "omnimarket", "commit": "a" * 40}]},
            "containment could not be read",
        ),
        (
            {"reader_started_at": "2020-01-01T00:00:00+00:00"},
            "reader started before the change was merged",
        ),
        ({"running_line": "none"}, "readings could not be read"),
    ],
    ids=[
        "other-label",
        "other-ticket",
        "older-text",
        "not-met",
        "could-not-read",
        "no-repository",
        "containment-unreadable",
        "started-before-merge",
        "malformed-row",
    ],
)
def test_lab_reading_held_for_each_reason(
    world: World, changed: dict[str, Any], named: str
) -> None:
    outcome, linear = run(world, rows(reading(world, **changed)))
    assert_held(outcome, linear, "AC2 is open", named)


def test_lab_reading_held_revision_lacks_the_change(world: World) -> None:
    before = _advance(world)
    stale = reading(world, revisions=[{"repository": "omnimarket", "commit": before}])
    outcome, linear = run(world, rows(stale))
    assert_held(outcome, linear, "AC2 is open", "lacks the merged change omnimarket#8")


def test_lab_reading_held_newer_not_met_wins(world: World) -> None:
    newer = reading(world, verdict="not_met", read_at=at(3))
    outcome, linear = run(world, rows(newer, reading(world)))
    assert_held(outcome, linear, "verdict is not met")


def test_lab_reading_held_no_source_declared(world: World) -> None:
    outcome, linear = run(world, None)
    assert_held(outcome, linear, "no source of readings is declared")


def test_lab_reading_held_unread_is_not_absent(world: World) -> None:
    outcome, linear = run(world, None, broken=True)
    assert_held(outcome, linear, "readings could not be read")
    assert "no lab reading" not in "\n".join(outcome.missing)


def test_lab_reading_held_no_merged_change(world: World) -> None:
    world.watcher()
    _git(world.clone, "update-ref", "-d", "refs/remotes/origin/dev")
    outcome, linear = run(world, rows(reading(world)))
    assert_held(outcome, linear, "AC2 is open", "merged changes")


@pytest.mark.parametrize(
    "changed",
    [
        {"reader_started_at": "2099-01-01T00:00:00+00:00"},
        {"reader_started_at": "2026-12-20T10:00:00"},
        {"author_lanes": ["writer"]},
        {"running_line": "none"},
        {"running_line": "run 1 ended status=failed"},
        {"expected": {"comparison": "absent", "value": "status=ok"}},
        {"expected": {"comparison": "equals", "value": "status=ok"}},
        {"read_at": "2026-12-20T10:00:00"},
        {"revisions": []},
        {"revisions": [{"repository": "omnimarket", "commit": "abc123"}]},
        {"surprise": 1},
    ],
)
def test_lab_reading_held_record_refuses(world: World, changed: dict[str, Any]) -> None:
    from pydantic import ValidationError

    from omnimarket.models.criterion_reading import ModelCriterionReading

    ModelCriterionReading.model_validate(reading(world))
    with pytest.raises(ValidationError):
        ModelCriterionReading.model_validate(reading(world, **changed))


def test_lab_reading_held_merge_time_unread() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
        decide_eligibility,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
        parse_falsifiers,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        ModelTicketEvidence,
    )

    commit, revision = "a" * 40, "b" * 40
    row = {
        "ticket_id": TICKET,
        "label": "AC2",
        "criterion_hash": contract_pin_hashes(DESCRIPTION)["AC2"],
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": revision}],
        "running_path": "node_sprint_closer_effect",
        "running_line": "status=ok",
        "command": "onex run node_sprint_closer_effect",
        "expected": {"comparison": "equals", "value": "status=ok"},
        "read_at": at(2),
        "reader_started_at": at(1),
        "reader_lane": "reader-lane",
        "reader_run": "run-reader",
        "control_command": "onex run node_sprint_closer_effect --stopped",
        "control_line": "status=failed",
    }
    evidence = ModelTicketEvidence.model_validate(
        {
            "ticket_id": TICKET,
            "criteria": ("AC2",),
            "falsifiers": parse_falsifiers(INTEGRATED_LINE),
            "criterion_hashes": contract_pin_hashes(DESCRIPTION),
            "readings": (row,),
            "work_claims": tuple(work_record(TICKET, ())),
            "merged_states": (
                {
                    "repository": "omnimarket",
                    "revision": revision,
                    "merged": True,
                    "commit": revision,
                },
            ),
            "merged_changes": (
                {"repository": "omnimarket", "name": "omnimarket#7", "commit": commit},
            ),
            "containments": (
                {
                    "repository": "omnimarket",
                    "commit": commit,
                    "revision": revision,
                    "contained": True,
                },
            ),
        }
    )
    held = decide_eligibility(evidence).lab_holds
    assert [h.reason.value for h in held] == ["merge_time_unread"]


def test_readings_owed_names_label_hash_and_repositories(world: World) -> None:
    outcome, _ = run(world, rows())
    assert owed(outcome) == [
        (TICKET, "AC2", contract_pin_hashes(DESCRIPTION)["AC2"], ("omnimarket",))
    ]


def test_readings_owed_not_for_a_ticket_with_another_open_point(
    world: World,
) -> None:
    other = DESCRIPTION + "- [ ] AC3: three -- falsifier: somebody looks\n"
    outcome, _ = run(world, rows(), description=other)
    assert owed(outcome) == []


def test_readings_owed_not_for_a_ticket_with_an_open_pull_request(
    world: World,
) -> None:
    world.watcher(
        watcher_pr(7, "MERGED", f"fix({TICKET}): the work"),
        watcher_pr(9, "OPEN", f"fix({TICKET}): more"),
    )
    outcome, _ = run(world, rows())
    assert owed(outcome) == []


def test_readings_owed_of_a_run_are_sorted_and_stable() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        ModelReadingOwed,
        readings_owed_of,
    )

    def outcome(ticket_id: str, *labels: str) -> ModelTicketOutcome:
        return ModelTicketOutcome(
            ticket_id=ticket_id,
            verdict="leave",
            action="no_change",
            readings_owed=tuple(
                ModelReadingOwed(
                    ticket_id=ticket_id,
                    label=label,
                    criterion_hash="a" * 64,
                    repositories=("omnimarket",),
                )
                for label in labels
            ),
        )

    a, b = outcome("OMN-1", "AC10", "AC2"), outcome("OMN-2", "AC1")
    listed = readings_owed_of((b, a))
    assert listed == readings_owed_of((a, b))
    assert [(o.ticket_id, o.label) for o in listed] == [
        ("OMN-1", "AC2"),
        ("OMN-1", "AC10"),
        ("OMN-2", "AC1"),
    ]


def test_lab_reading_held_companion_prefix_comes_from_the_overlay(
    world: World,
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        merged_changes_of,
    )

    sources = world.sources(Linear(DESCRIPTION))
    overlay = sources.overlay.model_copy(update={"evidence_subject_prefix": "proof("})
    _git(
        world.clone,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        f"proof({TICKET}): companion",
    )
    head = _git(world.clone, "rev-parse", "HEAD").strip()
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)

    result = merged_changes_of(TICKET, (), sources.closeout.home_root, overlay)

    assert result is not None
    assert [c.commit for c in result] == [world.sha]


def test_lab_reading_held_record_keeps_the_bound_check(world: World) -> None:
    from omnimarket.models.criterion_reading import ModelCriterionReading

    row = reading(world, bound_check="dod-one")
    assert ModelCriterionReading.model_validate(row).bound_check == "dod-one"
    assert ModelCriterionReading.model_validate(reading(world)).bound_check == ""
