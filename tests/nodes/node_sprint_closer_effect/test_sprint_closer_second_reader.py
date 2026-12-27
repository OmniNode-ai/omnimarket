# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second worker's reading answers a requirement the closer cannot read as a test run (OMN-28336).

Every closer case drives ``run_ticket`` over the production wiring with the real closeout decision node.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from omnimarket.occ_contract_pin import contract_pin_hashes
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    COMMAND,
    TICKET,
    UNIT,
    Dod,
    Linear,
    World,
    _git,
    assert_done,
    assert_held,
    declare_authorship,
    needs_lab,
    stored_rows,
    unit,
    watcher_pr,
    words_digest,
    work_record,
)

pytestmark = pytest.mark.unit

UNREADABLE = "- [ ] AC1: one -- falsifier: somebody looks\n"
OTHER_TEST = "- [ ] AC1: one -- falsifier: uv run pytest tests/test_other.py -q\n"
INTEGRATED = "- [ ] AC2: integrated: on a lab host the change runs\n"
CONTRACT = f"contracts/{TICKET}.yaml"


@pytest.fixture(autouse=True)
def stored_run_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored limit on the age of a recorded run."""
    monkeypatch.setattr(
        recorded,
        "load_store_setting",
        lambda _id, model: model(recorded_run_max_age_s=86400),
    )


def lab_run(sources: Any, sha: str) -> None:
    """A lab host's recorded run of the check's command at ``sha``."""
    receipt, request = unit(sha)
    sources.recorded_runs = lambda: ([receipt], [request])


def at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


def commit_contract(world: World, hours: float = 0.0) -> None:
    """Commit the contract file on the default branch with a committer time ``hours`` from now."""
    path = world.clone / CONTRACT
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"ticket_id: {TICKET}\n# {hours}\n", encoding="utf-8")
    _git(world.clone, "add", CONTRACT)
    subprocess.run(
        [
            *("git", "-C", str(world.clone), "-c", "user.name=t"),
            *("-c", "user.email=t@t", "commit", "-q", "-m", "chore: the contract"),
        ],
        check=True,
        capture_output=True,
        env={**scrub_git_location_env(os.environ), "GIT_COMMITTER_DATE": at(hours)},
    )
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path, monkeypatch)
    commit_contract(built)
    return built


def reading(world: World, description: str, **changed: Any) -> dict[str, Any]:
    return {
        "ticket_id": TICKET,
        "label": "AC1",
        "criterion_hash": contract_pin_hashes(description)["AC1"],
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": world.sha}],
        "running_path": "node_sprint_closer_effect",
        "running_line": "run 1 ended status=ok",
        "command": "uv run pytest tests/test_one.py -q",
        "expected": {"comparison": "contains", "value": "status=ok"},
        "control_command": "onex run node_sprint_closer_effect --stopped",
        "control_line": "run 1 ended status=failed",
        "read_at": at(3),
        "reader_lane": "reader-lane",
        "reader_run": "run-reader",
        "reader_started_at": at(2),
        "bound_check": "c1",
        "check_run": UNIT,
        "check_digest": words_digest(COMMAND),
        **changed,
    }


def run(
    world: World,
    readings: list[dict[str, Any]] | None,
    description: str = UNREADABLE,
    *,
    check: dict[str, Any] | None = None,
    broken: bool = False,
    ran_at: str = "",
) -> tuple[ModelTicketOutcome, Linear]:
    linear = Linear(description)
    dod = Dod(world.sha)
    needs_lab(dod)
    dod.state["checks"][0].update(check or {})
    sources = world.sources(linear, dod=dod)
    lab_run(sources, ran_at or world.sha)

    def read() -> list[bytes]:
        if broken:
            raise ConnectionError("broker refused")
        return stored_rows(readings or [])

    if readings is not None or broken:
        sources.criterion_readings = read
    sources.work_record = work_record
    declare_authorship(world, sources)
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=("Owner",),
        actor="test (none)",
        dry_run=False,
    )
    return sources.run_ticket(plan, TICKET), linear


@pytest.mark.parametrize("description", [UNREADABLE, OTHER_TEST])
def test_second_reader_answers(world: World, description: str) -> None:
    outcome, linear = run(world, [reading(world, description)], description)
    assert_done(outcome, linear)
    assert any("reader-lane run run-reader on check c1" in e for e in outcome.evidence)
    assert outcome.readings_owed == ()


def test_second_reader_answers_only_when_the_reading_is_there(world: World) -> None:
    outcome, linear = run(world, [])
    assert_held(outcome, linear, "AC1 is open", "no lab reading")


def test_second_reader_answers_newest_wins(world: World) -> None:
    older = reading(world, UNREADABLE, verdict="not_met", read_at=at(2.5))
    outcome, linear = run(world, [reading(world, UNREADABLE), older])
    assert_done(outcome, linear)


@pytest.mark.parametrize(
    ("bound_check", "check"),
    [
        ("", {}),
        ("c2", {}),
        ("c1", {"binds_ac": ["AC9"]}),
        ("c1", {"proof_class": "content"}),
        ("c1", {"status": "failed", "lab_commands": []}),
    ],
    ids=["none-named", "unknown", "other-label", "not-behaviour", "failed"],
)
def test_second_reader_check_must_pass_here_and_bind_the_label(
    world: World, bound_check: str, check: dict[str, Any]
) -> None:
    row = reading(world, UNREADABLE, bound_check=bound_check)
    outcome, linear = run(world, [row], check=check)
    assert_held(outcome, linear, "AC1")
    assert not any("reader-lane" in e for e in outcome.evidence)


def test_second_reader_check_other_than_the_named_one(world: World) -> None:
    row = reading(world, UNREADABLE, bound_check="c2")
    outcome, linear = run(world, [row])
    assert_held(outcome, linear, "AC1 is open", "names no passing behaviour check")


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({"criterion_hash": "0" * 64}, "older text"),
        ({"verdict": "not_met"}, "verdict is not met"),
        ({"verdict": "could_not_read"}, "could not read it"),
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
    ids=["older-text", "not-met", "unread", "containment", "before-merge", "malformed"],
)
def test_second_reader_held_for_each_reason(
    world: World, changed: dict[str, Any], named: str
) -> None:
    outcome, linear = run(world, [reading(world, UNREADABLE, **changed)])
    assert_held(outcome, linear, "AC1 is open", named)


def test_second_reader_held_revision_lacks_a_merged_change(world: World) -> None:
    stale = world.sha
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", f"fix({TICKET}): (#8)")
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)
    world.watcher(
        watcher_pr(7, "MERGED", f"fix({TICKET}): the work"),
        watcher_pr(8, "MERGED", f"fix({TICKET}): the rest"),
    )
    row = reading(
        world,
        UNREADABLE,
        revisions=[{"repository": "omnimarket", "commit": stale}],
    )
    outcome, linear = run(world, [row], ran_at=head)
    assert_held(outcome, linear, "AC1 is open", "lacks the merged change")


def test_second_reader_held_reader_started_before_the_contract_changed(
    world: World,
) -> None:
    commit_contract(world, hours=2.5)
    outcome, linear = run(world, [reading(world, UNREADABLE)])
    assert_held(outcome, linear, "AC1 is open", "last change of the contract file")


def test_second_reader_held_contract_change_time_unread(world: World) -> None:
    linear = Linear(UNREADABLE)
    dod = Dod(world.sha)
    needs_lab(dod)
    dod.state["contract_repo_path"] = "contracts/absent.yaml"
    sources = world.sources(linear, dod=dod)
    lab_run(sources, world.sha)
    rows = stored_rows([reading(world, UNREADABLE)])
    sources.criterion_readings = lambda: rows
    sources.work_record = work_record
    declare_authorship(world, sources)
    plan = ModelSprintCloserPlan(
        project_id="p", owner_assignees=("Owner",), actor="t", dry_run=False
    )
    outcome = sources.run_ticket(plan, TICKET)
    assert_held(outcome, linear, "AC1 is open", "contract file could not be read")


def test_second_reader_held_no_source_and_unread_are_not_absent(world: World) -> None:
    outcome, linear = run(world, None)
    assert_held(outcome, linear, "AC1 is open")
    assert "lab reading" not in "\n".join(outcome.missing)
    outcome, linear = run(world, None, broken=True)
    assert_held(outcome, linear, "AC1 is open", "readings could not be read")


def test_owed_kind_listed_for_the_bound_test(world: World) -> None:
    outcome, _ = run(world, [])
    assert [(o.label, o.kind.value, o.checks) for o in outcome.readings_owed] == [
        ("AC1", "judge_bound_test", ("c1",))
    ]


def test_owed_kind_listed_for_both_kinds(world: World) -> None:
    outcome, _ = run(world, [], UNREADABLE + INTEGRATED)
    assert [(o.label, o.kind.value, o.checks) for o in outcome.readings_owed] == [
        ("AC1", "judge_bound_test", ("c1",)),
        ("AC2", "read_running_system", ()),
    ]


def test_owed_kind_listed_not_when_something_else_stops_the_ticket(
    world: World,
) -> None:
    other = UNREADABLE + "- [ ] AC3: three -- falsifier: somebody looks\n"
    outcome, _ = run(world, [], other)
    assert outcome.readings_owed == ()
