# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second worker's reading counts only with proof of the reader, the control and the merged revision (OMN-28563).

Each case runs for an "integrated:" requirement and for a test requirement a second reading answers, through
``run_ticket`` over the production wiring. The sources of readings and of the work record are injected here.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from omnimarket.occ_contract_pin import contract_pin_hashes
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    TICKET,
    Dod,
    Linear,
    World,
    _git,
    assert_done,
    assert_held,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class Kind:
    name: str
    label: str
    description: str
    bound_check: str


KINDS = (
    Kind(
        "integrated",
        "AC2",
        "- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py -q\n"
        "- [ ] AC2: integrated: on a lab host the change runs\n",
        "",
    ),
    Kind("test", "AC1", "- [ ] AC1: one -- falsifier: somebody looks\n", "c1"),
)


@pytest.fixture(params=KINDS, ids=lambda k: k.name)
def kind(request: pytest.FixtureRequest) -> Kind:
    built: Kind = request.param
    return built


def commit_contract(world: World) -> None:
    """Commit the contract file on the default branch now, so a reader that starts later read this contract."""
    path = world.clone / "contracts" / f"{TICKET}.yaml"
    path.parent.mkdir()
    path.write_text(f"ticket_id: {TICKET}\n", encoding="utf-8")
    _git(world.clone, "add", str(path))
    subprocess.run(
        [
            *("git", "-C", str(world.clone), "-c", "user.name=t"),
            *("-c", "user.email=t@t", "commit", "-q", "-m", "chore: the contract"),
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(
        world.clone,
        "update-ref",
        "refs/remotes/origin/dev",
        _git(world.clone, "rev-parse", "HEAD"),
    )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path, monkeypatch)
    commit_contract(built)
    return built


def at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


def claim(lane: str, run: str, parent: str, hours: float, ticket: str = TICKET) -> Any:
    return {
        "ticket_id": ticket,
        "lane": lane,
        "run": run,
        "parent": parent,
        "opened_at": at(hours),
    }


AUTHOR = ("author-lane", "run-author", "session-a")
READER = ("reader-lane", "run-reader", "session-b")


def record(*extra: Any) -> list[Any]:
    """The author's claim before the merge and the reader's after it."""
    return [claim(*AUTHOR, hours=-1), claim(*READER, hours=1), *extra]


def reading(world: World, kind: Kind, **changed: Any) -> dict[str, Any]:
    row = {
        "ticket_id": TICKET,
        "label": kind.label,
        "criterion_hash": contract_pin_hashes(kind.description)[kind.label],
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": world.sha}],
        "running_path": "node_sprint_closer_effect",
        "running_line": "the service is ready",
        "command": "onex run node_sprint_closer_effect",
        "expected": {"comparison": "contains", "value": "ready"},
        "control_command": "onex run node_sprint_closer_effect --stopped",
        "control_line": "the service is down",
        "read_at": at(3),
        "reader_lane": "reader-lane",
        "reader_run": "run-reader",
        "reader_started_at": at(2),
        "bound_check": kind.bound_check,
        **changed,
    }
    return {name: value for name, value in row.items() if value is not None}


def stored(row: dict[str, Any], hours: float = 0) -> bytes:
    base = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(hours=hours)
    return json.dumps({"row": row, "stored_at": base.isoformat()}).encode()


def run(
    world: World,
    kind: Kind,
    publications: Sequence[bytes],
    *,
    claims: list[Any] | None = None,
    record_broken: bool = False,
    no_record: bool = False,
    checks: list[dict[str, Any]] | None = None,
) -> tuple[ModelTicketOutcome, Linear]:
    linear = Linear(kind.description)
    dod = Dod(world.sha)
    for changed in checks or ():
        dod.state["checks"].append({**dod.state["checks"][0], **changed})
    sources = world.sources(linear, dod=dod)
    sources.criterion_readings = lambda: list(publications)

    def work_record(ticket_id: str, runs: Sequence[str]) -> list[Any]:
        if record_broken:
            raise ConnectionError("ledger refused")
        from omnimarket.nodes.node_sprint_closer_effect.models import ModelWorkClaim

        rows = record() if claims is None else claims
        return [
            ModelWorkClaim.model_validate(c)
            for c in rows
            if c["ticket_id"] == ticket_id or c["run"] in runs
        ]

    if not no_record:
        sources.work_record = work_record
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=("Owner",),
        actor="test (none)",
        dry_run=False,
    )
    return sources.run_ticket(plan, TICKET), linear


def held(outcome: ModelTicketOutcome, linear: Linear, kind: Kind, named: str) -> None:
    assert_held(outcome, linear, f"{kind.label} is open", named)


def side_commit(world: World, tree_of: str, *, keep: bool) -> str:
    """A commit off the base branch: with the files of ``tree_of`` when kept, with one more file when not."""
    if keep:
        return _git(world.clone, "commit-tree", f"{tree_of}^{{tree}}", "-m", "side")
    _git(world.clone, "checkout", "-q", "-b", "side", tree_of)
    (world.clone / "more.txt").write_text("more\n", encoding="utf-8")
    _git(world.clone, "add", "more.txt")
    _git(world.clone, "commit", "-q", "-m", "chore: more")
    return _git(world.clone, "rev-parse", "HEAD")


# --- AC1 -------------------------------------------------------------------------------------------------------------


def test_reader_is_not_the_author_full_reading_answers(
    world: World, kind: Kind
) -> None:
    outcome, linear = run(world, kind, [stored(reading(world, kind))])
    assert_done(outcome, linear)


@pytest.mark.parametrize(
    ("claims", "named"),
    [
        # The reading's own word names another lane; the record says the run is the author's.
        (
            lambda: [claim("author-lane", "run-reader", "session-a", -1)],
            "the reader is an author of the change",
        ),
        (
            lambda: record(claim("reader-lane", "run-earlier", "session-b", -2)),
            "the reader is an author of the change",
        ),
        (
            lambda: [
                claim(*AUTHOR, hours=-1),
                claim("second-job", "run-reader", "session-a", 1),
            ],
            "shares the session of an author",
        ),
        (
            lambda: [
                claim("session-a", "run-author", "", -1),
                claim("second-job", "run-reader", "session-a", 1),
            ],
            "shares the session of an author",
        ),
        (
            lambda: [
                claim(*AUTHOR, hours=-1),
                claim("session-a", "run-reader", "", 1),
            ],
            "shares the session of an author",
        ),
        (lambda: [claim(*AUTHOR, hours=-1)], "the reader's run has no CLAIM"),
        (lambda: [claim(*READER, hours=1)], "no author of the change is recorded"),
        (
            lambda: record(claim("other", "run-reader", "session-c", 1)),
            "more than one lane",
        ),
    ],
    ids=[
        "author-run",
        "author-lane",
        "sibling-job",
        "job-of-the-author-session-lane",
        "the-author-session-lane",
        "no-claim",
        "no-author",
        "two-lanes-one-run",
    ],
)
def test_reader_is_not_the_author_each_reason(
    world: World, kind: Kind, claims: Any, named: str
) -> None:
    outcome, linear = run(world, kind, [stored(reading(world, kind))], claims=claims())
    held(outcome, linear, kind, named)


def test_reader_is_not_the_author_unread_record_is_unread(
    world: World, kind: Kind
) -> None:
    row = [stored(reading(world, kind))]
    outcome, linear = run(world, kind, row, record_broken=True)
    held(outcome, linear, kind, "the work record could not be read")
    outcome, linear = run(world, kind, row, no_record=True)
    held(outcome, linear, kind, "no work record is declared")


def test_reader_is_not_the_author_claims_come_from_claim_rows() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        work_claims_of,
    )

    found = work_claims_of(
        [
            "2026-12-01T10:00:00Z | CLAIM | lane=reader-lane | ticket=OMN-1 | run=run-reader | parent=session-b | text",
            "2026-12-01T11:00:00Z | STATUS | lane=reader-lane | ticket=OMN-1 | run=run-other",
        ]
    )
    assert [(c.ticket_id, c.lane, c.run, c.parent) for c in found] == [
        ("OMN-1", "reader-lane", "run-reader", "session-b")
    ]
    assert found[0].opened_at == datetime(2026, 12, 1, 10, tzinfo=UTC)


# --- AC2 -------------------------------------------------------------------------------------------------------------


def test_control_fails_the_same_expectation_answers(world: World, kind: Kind) -> None:
    outcome, linear = run(world, kind, [stored(reading(world, kind))])
    assert_done(outcome, linear)


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        (
            {"control_line": "the service is not ready"},
            "the control also satisfies the expectation",
        ),
        ({"control_line": None, "control_command": None}, "has no control"),
        ({"control_line": "none"}, "has no control"),
        ({"control_command": " "}, "has no control"),
    ],
    ids=["different-but-satisfies", "older-row", "filler", "no-command"],
)
def test_control_fails_the_same_expectation_each_reason(
    world: World, kind: Kind, changed: dict[str, Any], named: str
) -> None:
    outcome, linear = run(world, kind, [stored(reading(world, kind, **changed))])
    held(outcome, linear, kind, named)


def test_control_fails_the_same_expectation_newer_without_one_wins(
    world: World, kind: Kind
) -> None:
    bare = reading(world, kind, control_line=None, control_command=None)
    outcome, linear = run(
        world, kind, [stored(reading(world, kind), 1), stored(bare, 2)]
    )
    held(outcome, linear, kind, "has no control")


# --- AC3 -------------------------------------------------------------------------------------------------------------


def revisions(commit: str) -> list[dict[str, str]]:
    return [{"repository": "omnimarket", "commit": commit}]


def test_revision_is_merged_later_commit_off_the_base_branch_is_held(
    world: World, kind: Kind
) -> None:
    side = side_commit(world, world.sha, keep=False)
    row = reading(world, kind, revisions=revisions(side))
    outcome, linear = run(world, kind, [stored(row)])
    held(outcome, linear, kind, "is not merged")


def test_revision_is_merged_same_tree_as_a_merged_change_answers(
    world: World, kind: Kind
) -> None:
    side = side_commit(world, world.sha, keep=True)
    row = reading(world, kind, revisions=revisions(side))
    outcome, linear = run(world, kind, [stored(row)])
    assert_done(outcome, linear)


def test_revision_is_merged_past_the_merge_on_the_base_branch_answers(
    world: World, kind: Kind
) -> None:
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", "chore: later")
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)
    row = reading(world, kind, revisions=revisions(head))
    outcome, linear = run(world, kind, [stored(row)])
    assert_done(outcome, linear)


def test_revision_is_merged_same_tree_in_another_repository_is_not(
    world: World,
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        merged_states_of,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models import ModelMergedChange

    side = side_commit(world, world.sha, keep=True)
    overlay = world.sources(Linear()).overlay

    def merged(repository: str) -> bool | None:
        change = ModelMergedChange(repository=repository, name="x", commit=world.sha)
        (state,) = merged_states_of(
            [("omnimarket", side)], [change], world.home, overlay
        )
        return state.merged

    assert merged("omnimarket") is True
    assert merged("omnibase_core") is False


# --- AC4 -------------------------------------------------------------------------------------------------------------

OTHER_READER = ("other-reader", "run-other", "session-c")


def refusal(world: World, kind: Kind, **changed: Any) -> dict[str, Any]:
    return reading(
        world,
        kind,
        verdict="not_met",
        reader_lane="other-reader",
        reader_run="run-other",
        read_at=at(2.5),
        **changed,
    )


@pytest.mark.parametrize("refusal_stored", [1, 3], ids=["older", "newer"])
def test_joined_by_run_and_digest_two_runs_disagree(
    world: World, kind: Kind, refusal_stored: int
) -> None:
    rows = [
        stored(refusal(world, kind), refusal_stored),
        stored(reading(world, kind), 2),
    ]
    outcome, linear = run(
        world, kind, rows, claims=record(claim(*OTHER_READER, hours=1))
    )
    held(
        outcome,
        linear,
        kind,
        "disagree" if refusal_stored == 1 else "verdict is not met",
    )


def test_joined_by_run_and_digest_one_run_replaces_its_own(
    world: World, kind: Kind
) -> None:
    older = reading(world, kind, verdict="not_met", read_at=at(2.5))
    outcome, linear = run(
        world, kind, [stored(older, 1), stored(reading(world, kind), 2)]
    )
    assert_done(outcome, linear)


@pytest.mark.parametrize(
    "changed",
    [
        {"criterion_hash": "0" * 64},
        {"revisions": [{"repository": "omnimarket", "commit": "a" * 40}]},
    ],
    ids=["older-words", "other-revision"],
)
def test_joined_by_run_and_digest_another_join_is_not_a_disagreement(
    world: World, kind: Kind, changed: dict[str, Any]
) -> None:
    rows = [stored(refusal(world, kind, **changed), 1), stored(reading(world, kind), 2)]
    outcome, linear = run(world, kind, rows)
    assert_done(outcome, linear)


def test_joined_by_run_and_digest_older_words(world: World, kind: Kind) -> None:
    row = reading(world, kind, criterion_hash="0" * 64)
    outcome, linear = run(world, kind, [stored(row)])
    held(outcome, linear, kind, "older text")


def test_joined_by_run_and_digest_one_check_name_two_results(world: World) -> None:
    kind = KINDS[1]
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        checks=[{"status": "failed"}],
    )
    held(outcome, linear, kind, "more than one check result")


# --- AC5 -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("again", [1, 3], ids=["same-stamp", "later-stamp"])
def test_late_redelivery_changes_nothing(world: World, kind: Kind, again: int) -> None:
    older = reading(world, kind)
    newer = reading(world, kind, verdict="not_met", read_at=at(3.5))
    rows = [stored(older, 1), stored(newer, 2), stored(older, again)]
    outcome, linear = run(world, kind, rows)
    held(outcome, linear, kind, "verdict is not met")


def test_late_redelivery_changes_nothing_the_reading_time_does_not_order(
    world: World, kind: Kind
) -> None:
    earlier_word = reading(world, kind, verdict="not_met", read_at=at(2.5))
    outcome, linear = run(
        world, kind, [stored(reading(world, kind), 1), stored(earlier_word, 2)]
    )
    held(outcome, linear, kind, "verdict is not met")


def test_late_redelivery_changes_nothing_without_a_stored_time_is_unread(
    world: World, kind: Kind
) -> None:
    row = json.dumps({"row": reading(world, kind)}).encode()
    outcome, linear = run(world, kind, [row])
    held(outcome, linear, kind, "readings could not be read")
