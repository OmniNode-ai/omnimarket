# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second worker's reading counts only with proof of the reader, the control and the merged revision (OMN-28563).

Each case runs for an "integrated:" requirement and for a test requirement a second reading answers, through
``run_ticket`` over the production wiring. The sources of readings and of the work record are injected here.
"""

from __future__ import annotations

import hashlib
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

from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    merged_changes_of,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from omnimarket.occ_contract_pin import contract_pin_hashes
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    CHECK_WORDS,
    COMMAND,
    TICKET,
    UNIT,
    Dod,
    Linear,
    World,
    _git,
    assert_done,
    assert_held,
    at,
    needs_lab,
    unit,
    words_digest,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def stored_run_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored limit on the age of a recorded run."""
    monkeypatch.setattr(
        recorded,
        "load_store_setting",
        lambda _id, model: model(recorded_run_max_age_s=86400),
    )
    store_authorship_limit(monkeypatch, 86400)


def store_authorship_limit(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """The stored limit on the age of a read of who authored."""
    monkeypatch.setattr(
        sprint_closer_sources,
        "load_store_setting",
        lambda _id, model: model(authorship_read_max_age_s=seconds),
        raising=False,
    )


def expected_revision(sources: Any) -> str:
    """The merged changes a read of who authored has to have been made for."""
    merged, _ = sources._pr_facts(TICKET, sources.pr_state())
    changes = merged_changes_of(
        TICKET, merged, sources.closeout.home_root, sources.overlay
    )
    assert changes is not None
    return ",".join(sorted(f"{c.repository}@{c.commit or c.name}" for c in changes))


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
        "check_run": UNIT if kind.bound_check else None,
        "check_digest": words_digest(COMMAND) if kind.bound_check else None,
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
    checked_at: str | None = None,
    clones: bool = True,
    closer_run: bool = False,
    runs: Sequence[tuple[bytes, bytes]] | None = None,
    lab_commands: Sequence[str] = (COMMAND,),
    authorship: Any = "complete",
    clock: Any = None,
) -> tuple[ModelTicketOutcome, Linear]:
    linear = Linear(kind.description)
    dod = Dod(world.sha)
    dod.state["checks"][0]["product_clones"] = [
        {
            "repo_root": str(world.clone),
            "freshness": "fresh",
            "head_sha": checked_at or world.sha,
        }
    ][: 1 if clones else 0]
    if kind.bound_check and not closer_run:
        needs_lab(dod, lab_commands)
    for changed in checks or ():
        dod.state["checks"].append({**dod.state["checks"][0], **changed})
    sources = world.sources(linear, dod=dod)
    sources.criterion_readings = lambda: list(publications)
    units = [unit(checked_at or world.sha)] if runs is None else list(runs)
    sources.recorded_runs = lambda: ([u[0] for u in units], [u[1] for u in units])
    if authorship == "complete":
        authorship = full_authorship()
    if authorship is not None:
        sources.authorship_record = lambda _ticket: authorship(
            expected_revision(sources)
        )
    if clock is not None:
        sources.clock = clock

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
        (
            lambda: [
                claim(*AUTHOR, hours=-1),
                claim("reader-lane", "run-elsewhere", "session-b", 1),
            ],
            "the reader's run has no CLAIM",
        ),
        (
            lambda: [
                claim(*AUTHOR, hours=-1),
                claim("reader-lane", "run-reader", "", 1),
            ],
            "cannot be looked up",
        ),
        (
            lambda: record(claim("reader-lane", "run-later", "session-b", 2)),
            "the reader is an author of the change",
        ),
        (lambda: [claim(*READER, hours=1)], "no author of the change is recorded"),
        (
            lambda: record(claim("other", "run-reader", "session-c", 1)),
            "more than one lane",
        ),
    ],
    ids=[
        "author-run",
        "author-lane",
        "job-of-the-author-session-lane",
        "the-author-session-lane",
        "no-claim",
        "no-claim-of-this-run",
        "no-parent-cell",
        "a-claim-after-the-merge",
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


SOURCES = (
    "contract_proposers",
    "change_committers",
    "verdict_commenters",
    "reader_closing_row",
)


def full_authorship(*sources_named: tuple[str, str], **changed: Any) -> Any:
    """The reads of who authored: every one complete and naming nobody, but for what a case names.

    The reader's closing row shows that it only read. A field the models of an older revision lack is left out, so
    that a case run there fails on the verdict and not on its own input.
    """
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        EnumAuthorshipSource,
        ModelAuthorshipRead,
        ModelAuthorshipRecord,
    )

    named = dict(sources_named)
    known = {source.value for source in EnumAuthorshipSource}

    def build(revision: str) -> Any:
        reads = []
        for source in SOURCES:
            if source not in known or source in changed.get("left_out", ()):
                continue
            row = {
                "source": source,
                "ticket_id": TICKET,
                "complete": changed.get("complete", {}).get(source, True),
                "read_at": changed.get("read_at") or at(0),
                "revision": changed.get("revision", revision),
                "names": [named[source]] if source in named else [],
            }
            if source == changed.get("only"):
                row.update(changed["row"])
            reads.append(
                {k: v for k, v in row.items() if k in ModelAuthorshipRead.model_fields}
            )
        return ModelAuthorshipRecord.model_validate(
            {
                "reads": reads,
                "reading_only_runs": changed.get("reading_only_runs", ("run-reader",)),
            }
        )

    return build


def shared_parent() -> list[Any]:
    return [claim(*AUTHOR, hours=-1), claim("second-job", "run-reader", "session-a", 1)]


def second_job(world: World, kind: Kind) -> list[bytes]:
    return [stored(reading(world, kind, reader_lane="second-job"))]


def test_reader_is_not_the_author_a_shared_parent_read_everywhere_answers(
    world: World, kind: Kind
) -> None:
    outcome, linear = run(
        world,
        kind,
        second_job(world, kind),
        claims=shared_parent(),
        authorship=full_authorship(),
    )
    assert_done(outcome, linear)


@pytest.mark.parametrize(
    ("record_of", "named"),
    [
        (lambda: full_authorship(("change_committers", "session-a")), "session-a"),
        (lambda: full_authorship(("contract_proposers", "session-a")), "session-a"),
        (lambda: full_authorship(("verdict_commenters", "session-a")), "session-a"),
        (
            lambda: full_authorship(complete={"change_committers": False}),
            "change_committers",
        ),
        (
            lambda: full_authorship(left_out=("verdict_commenters",)),
            "verdict_commenters",
        ),
        (
            lambda: full_authorship(("contract_proposers", "second-job")),
            "proposed the binding",
        ),
        (
            lambda: full_authorship(("change_committers", "run-reader")),
            "the reader is an author",
        ),
    ],
    ids=[
        "parent-committed",
        "parent-proposed",
        "parent-gave-a-verdict",
        "unreadable-read",
        "missing-read",
        "reader-proposed",
        "reader-committed",
    ],
)
def test_reader_is_not_the_author_the_authorship_reads_hold(
    world: World, kind: Kind, record_of: Any, named: str
) -> None:
    outcome, linear = run(
        world,
        kind,
        second_job(world, kind),
        claims=shared_parent(),
        authorship=record_of(),
    )
    held(outcome, linear, kind, named)


def test_reader_is_not_the_author_a_proposer_in_the_contract_is_held(
    world: World, kind: Kind
) -> None:
    """With no declared record the contract on the default branch still says who proposed the binding."""
    path = world.clone / "contracts" / f"{TICKET}.yaml"
    path.write_text(
        f"ticket_id: {TICKET}\ncontext:\n  ac_binding_provenance:\n    dod-x:\n"
        "      - label: AC1\n        proposed_by: lane=reader-lane\n",
        encoding="utf-8",
    )
    _git(world.clone, "add", str(path))
    _git(world.clone, "commit", "-q", "-m", "chore: the binding")
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)
    row = reading(world, kind, revisions=revisions(head))
    outcome, linear = run(world, kind, [stored(row)], checked_at=head, authorship=None)
    held(outcome, linear, kind, "proposed the binding")


def test_reader_is_not_the_author_two_lanes_of_one_worker_session(
    world: World, kind: Kind
) -> None:
    claims = record()
    claims[0]["session"] = claims[1]["session"] = "worker-1"
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        claims=claims,
        authorship=full_authorship(),
    )
    held(outcome, linear, kind, "shares the session of an author")


@pytest.mark.parametrize("committed", [False, True], ids=["read-only", "committed"])
def test_reader_is_not_the_author_a_claim_that_only_read(
    world: World, kind: Kind, committed: bool
) -> None:
    claims = record(claim("reader-lane", "run-first", "session-b", -2))
    named = (("change_committers", "run-first"),) if committed else ()
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        claims=[*claims],
        authorship=full_authorship(
            *named, reading_only_runs=("run-first", "run-reader")
        ),
    )
    if committed:
        held(outcome, linear, kind, "the reader is an author of the change")
    else:
        assert_done(outcome, linear)


# A source counts as read only for this ticket, its merged changes and a time within the stored limit.


def decided(hours: float) -> Any:
    """A clock that reads one decision time, this many hours from now."""
    return lambda: datetime.now(UTC) + timedelta(hours=hours)


@pytest.mark.parametrize(
    ("changed", "source"),
    [
        ({"read_at": "+2400"}, "change_committers"),
        ({"read_at": "-1"}, "change_committers"),
        ({"revision": "d" * 40}, "change_committers"),
        ({"revision": ""}, "change_committers"),
        ({"ticket_id": "OMN-2"}, "change_committers"),
        ({"complete": False}, "reader_closing_row"),
        ({"read_at": "+2400"}, "contract_proposers"),
    ],
    ids=[
        "future-date",
        "before-the-last-merge",
        "wrong-revision",
        "empty-revision",
        "another-ticket",
        "incomplete",
        "future-proposers",
    ],
)
def test_reader_is_not_the_author_source_not_read(
    world: World, kind: Kind, changed: dict[str, Any], source: str
) -> None:
    row = dict(changed)
    if "read_at" in row:
        row["read_at"] = at(float(row["read_at"]))
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        authorship=full_authorship(only=source, row=row),
    )
    held(outcome, linear, kind, f"not read: {source}")


@pytest.mark.parametrize("source", SOURCES)
def test_reader_is_not_the_author_source_missing_alone(
    world: World, kind: Kind, source: str
) -> None:
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        authorship=full_authorship(left_out=(source,)),
    )
    held(outcome, linear, kind, f"not read: {source}")


def test_reader_is_not_the_author_source_older_than_the_stored_limit(
    world: World, kind: Kind
) -> None:
    outcome, linear = run(
        world, kind, [stored(reading(world, kind))], clock=decided(48)
    )
    held(outcome, linear, kind, "not read: contract_proposers")


def test_reader_is_not_the_author_source_within_the_stored_limit_answers(
    world: World, kind: Kind
) -> None:
    outcome, linear = run(world, kind, [stored(reading(world, kind))], clock=decided(1))
    assert_done(outcome, linear)


def test_reader_is_not_the_author_source_limit_not_stored_is_not_read(
    world: World, kind: Kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unstored(_id: str, _model: type) -> Any:
        raise LookupError("no record")

    monkeypatch.setattr(
        sprint_closer_sources, "load_store_setting", unstored, raising=False
    )
    outcome, linear = run(world, kind, [stored(reading(world, kind))])
    held(outcome, linear, kind, "authorship_read_max_age_s")


@pytest.mark.parametrize("parent", ["session-a", "session-b"])
def test_reader_is_not_the_author_no_closing_row_is_held(
    world: World, kind: Kind, parent: str
) -> None:
    claims = [claim(*AUTHOR, hours=-1), claim("second-job", "run-reader", parent, 1)]
    outcome, linear = run(
        world,
        kind,
        second_job(world, kind),
        claims=claims,
        authorship=full_authorship(reading_only_runs=()),
    )
    held(outcome, linear, kind, "no closing row of the reader")


@pytest.mark.parametrize("parent", ["session-a", "session-b"])
def test_reader_is_not_the_author_a_closing_row_that_only_read_answers(
    world: World, kind: Kind, parent: str
) -> None:
    claims = [claim(*AUTHOR, hours=-1), claim("second-job", "run-reader", parent, 1)]
    outcome, linear = run(world, kind, second_job(world, kind), claims=claims)
    assert_done(outcome, linear)


def test_reader_is_not_the_author_a_closing_row_with_a_commit_is_held(
    world: World, kind: Kind
) -> None:
    outcome, linear = run(
        world,
        kind,
        [stored(reading(world, kind))],
        authorship=full_authorship(("reader_closing_row", "run-reader")),
    )
    held(outcome, linear, kind, "the reader is an author of the change")


def test_reader_is_not_the_author_the_clock_is_read_once_per_decision(
    world: World, kind: Kind
) -> None:
    calls: list[int] = []

    def clock() -> datetime:
        calls.append(1)
        return datetime.now(UTC)

    outcome, linear = run(world, kind, [stored(reading(world, kind))], clock=clock)
    assert_done(outcome, linear)
    assert len(calls) == 1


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
        (
            {"control_line": "the service is ready"},
            "the control also satisfies the expectation",
        ),
        (
            {
                "expected": {"comparison": "equals", "value": "ready"},
                "running_line": "ready",
                "control_line": " ready ",
            },
            "the control also satisfies the expectation",
        ),
        (
            {
                "expected": {"comparison": "absent", "value": "error"},
                "control_line": "all well",
            },
            "the control also satisfies the expectation",
        ),
    ],
    ids=[
        "different-but-satisfies",
        "older-row",
        "filler",
        "no-command",
        "the-working-line",
        "equals",
        "absent",
    ],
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
    outcome, linear = run(world, kind, [stored(row)], checked_at=side)
    assert_done(outcome, linear)


def test_revision_is_merged_past_the_merge_on_the_base_branch_answers(
    world: World, kind: Kind
) -> None:
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", "chore: later")
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)
    row = reading(world, kind, revisions=revisions(head))
    outcome, linear = run(world, kind, [stored(row)], checked_at=head)
    assert_done(outcome, linear)


def test_revision_is_merged_base_commit_without_every_merge_is_held(
    world: World, kind: Kind
) -> None:
    _git(
        world.clone, "commit", "-q", "--allow-empty", "-m", f"fix({TICKET}): more (#8)"
    )
    head = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", head)
    outcome, linear = run(world, kind, [stored(reading(world, kind))])
    held(outcome, linear, kind, "lacks the merged change")


def test_revision_is_merged_tree_of_another_base_commit_is_not(
    world: World, kind: Kind
) -> None:
    side = side_commit(world, "origin/dev", keep=True)
    row = reading(world, kind, revisions=revisions(side))
    outcome, linear = run(world, kind, [stored(row)])
    held(outcome, linear, kind, "is not merged")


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


def test_revision_is_merged_every_merged_change_is_examined() -> None:
    """The second change in the order of examination is the one the revision lacks."""
    from omnimarket.models.criterion_reading import ModelCriterionReading
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        _change_hold,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        ModelChangeContainment,
        ModelMergedChange,
        ModelMergedState,
        ModelTicketEvidence,
    )

    merged_at = datetime(2026, 12, 1, tzinfo=UTC)
    repositories = ("omnibase_core", "omnimarket")
    changes = tuple(
        ModelMergedChange(
            repository=name, name=f"{name}#1", commit=letter * 40, merged_at=merged_at
        )
        for name, letter in zip(repositories, "ab", strict=True)
    )
    row = ModelCriterionReading.model_validate(
        {
            "ticket_id": TICKET,
            "label": "AC2",
            "criterion_hash": "0" * 64,
            "verdict": "met",
            "revisions": [{"repository": n, "commit": "c" * 40} for n in repositories],
            "running_path": "p",
            "running_line": "ready",
            "command": "c",
            "expected": {"comparison": "contains", "value": "ready"},
            "read_at": at(3),
            "reader_lane": "l",
            "reader_run": "r",
            "reader_started_at": at(2),
        }
    )
    ev = ModelTicketEvidence(
        ticket_id=TICKET,
        merged_states=tuple(
            ModelMergedState(
                repository=n, revision="c" * 40, merged=True, commit="c" * 40
            )
            for n in repositories
        ),
        containments=tuple(
            ModelChangeContainment(
                repository=c.repository,
                commit=c.commit or "",
                revision="c" * 40,
                contained=c.repository == "omnibase_core",
            )
            for c in changes
        ),
    )
    held_by = _change_hold(ev, row, changes)
    assert held_by is not None
    assert "omnimarket#1" in held_by[1]


def test_revision_is_merged_a_check_over_two_repositories_is_not_half_matched(
    world: World,
) -> None:
    """Two labels of one lab check run in two repositories: no one run, so no reading joins it."""
    from omnimarket.models.criterion_reading.model_recorded_check_run import (
        EnumRecordedRunReason,
        ModelRecordedRunAnswer,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        with_recorded_runs,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        ModelCheckResult,
        ModelTicketEvidence,
    )

    answers = tuple(
        ModelRecordedRunAnswer(
            evidence_id="c1",
            label=label,
            reason=EnumRecordedRunReason.ANSWERED,
            detail="exit 0",
            run=f"lw-{label}",
            repository=name,
            revision="c" * 40,
        )
        for label, name in (("AC1", "omnimarket"), ("AC2", "omnibase_core"))
    )
    check = ModelCheckResult(
        evidence_id="c1",
        status="not_run",
        binds=("AC1", "AC2"),
        lab_commands=(COMMAND,),
    )
    ev = ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=answers)
    (found,) = with_recorded_runs(ev).checks
    assert (found.run, found.revisions) == ("", ())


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
        checks=[{"status": "failed", "lab_commands": []}],
    )
    held(outcome, linear, kind, "more than one check result")


@pytest.mark.parametrize(
    "changed",
    [
        {"reader_lane": "reader-lane"},
        {
            "revisions": "and-one-more",
        },
    ],
    ids=["same-lane-two-runs", "overlapping-revisions"],
)
def test_joined_by_run_and_digest_disagreement_is_not_hidden(
    world: World, kind: Kind, changed: dict[str, Any]
) -> None:
    other = refusal(world, kind)
    other.update(changed)
    if changed.get("revisions"):
        other["revisions"] = [
            *revisions(world.sha),
            {"repository": "omnibase_core", "commit": "a" * 40},
        ]
    rows = [stored(other, 1), stored(reading(world, kind), 2)]
    outcome, linear = run(world, kind, rows)
    held(outcome, linear, kind, "disagree")


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({"check_run": None}, "the reading names no run of the check"),
        ({"check_digest": None}, "the reading names no digest of the check's words"),
        ({"check_run": "another-run"}, "judged another run of the check"),
        ({"check_digest": "0" * 64}, "judged other words of the check"),
    ],
    ids=["older-row-run", "older-row-digest", "other-run", "other-words"],
)
def test_joined_by_run_and_digest_each_field_of_the_reading(
    world: World, changed: dict[str, Any], named: str
) -> None:
    kind = KINDS[1]
    outcome, linear = run(world, kind, [stored(reading(world, kind, **changed))])
    held(outcome, linear, kind, named)


def test_joined_by_run_and_digest_a_check_of_the_closer_needs_a_recorded_run(
    world: World,
) -> None:
    kind = KINDS[1]
    words = words_digest(CHECK_WORDS)
    row = [stored(reading(world, kind, check_digest=words))]
    outcome, linear = run(world, kind, row, closer_run=True)
    held(outcome, linear, kind, "needs a recorded lab run")
    (owed,) = outcome.readings_owed
    (needed,) = owed.recorded_runs_needed
    assert (needed.check, needed.command, needed.revision) == (
        "c1",
        CHECK_WORDS,
        world.sha,
    )


def test_joined_by_run_and_digest_two_passes_of_the_closer_are_not_matched(
    world: World,
) -> None:
    """The closer gives a check a new run id on every pass, so a reading of one pass never counts."""
    kind = KINDS[1]
    row = [stored(reading(world, kind, check_run="pass-one"))]
    for _ in range(2):
        outcome, linear = run(world, kind, row, closer_run=True)
        held(outcome, linear, kind, "needs a recorded lab run")


def test_joined_by_run_and_digest_the_check_ran_another_revision(
    world: World,
) -> None:
    kind = KINDS[1]
    row = [stored(reading(world, kind))]
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", "chore: later")
    later = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", later)
    outcome, linear = run(world, kind, row, runs=[unit(later)])
    held(outcome, linear, kind, "judged another revision")


@pytest.mark.parametrize(
    "origin",
    ["https://github.com/another-owner/omnimarket.git", None],
    ids=["same-name-other-origin", "no-origin"],
)
def test_joined_by_run_and_digest_the_repository_is_the_whole_name(
    world: World, origin: str | None
) -> None:
    kind = KINDS[1]
    row = [stored(reading(world, kind))]
    if origin is None:
        _git(world.clone, "config", "--unset", "remote.origin.url")
    else:
        _git(world.clone, "remote", "set-url", "origin", origin)
    outcome, linear = run(world, kind, row)
    held(outcome, linear, kind, "origin")


def test_joined_by_run_and_digest_a_line_break_is_not_two_commands(
    world: World,
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        check_words_digest,
    )

    assert check_words_digest(["a b"]) == words_digest("a b")
    assert check_words_digest(["a\nb"]) != check_words_digest(["a", "b"])
    assert check_words_digest(["a  b"]) != check_words_digest(["a b"])
    assert check_words_digest(["a", "b"]) != check_words_digest(["b", "a"])
    assert check_words_digest(["x" * 4001]) != check_words_digest(["x" * 4000])


def test_joined_by_run_and_digest_one_unit_is_not_two_commands(world: World) -> None:
    kind = KINDS[1]
    second = COMMAND.replace("test_one.py", "test_two.py")
    row = [stored(reading(world, kind, check_digest=words_digest(COMMAND, second)))]
    outcome, linear = run(world, kind, row, lab_commands=(COMMAND, second))
    held(outcome, linear, kind, "not of all of them")


def test_joined_by_run_and_digest_an_older_digest_is_held(world: World) -> None:
    kind = KINDS[1]
    old = hashlib.sha256(" ".join(COMMAND.split()).encode()).hexdigest()
    outcome, linear = run(world, kind, [stored(reading(world, kind, check_digest=old))])
    held(outcome, linear, kind, "judged other words")


@pytest.mark.parametrize(
    "newer",
    [{"exit_code": 1}, {"status": "refused", "exit_code": None}],
    ids=["failed", "incomplete"],
)
def test_late_redelivery_changes_nothing_a_newer_run_voids_the_pass(
    world: World, newer: dict[str, Any]
) -> None:
    kind = KINDS[1]
    row = [stored(reading(world, kind))]
    later = unit(world.sha, unit_id="lw-0000000000000002", hours=-0.1, **newer)
    outcome, linear = run(world, kind, row, runs=[unit(world.sha), later])
    assert_held(outcome, linear, "AC1 is open")


def test_late_redelivery_changes_nothing_two_runs_at_one_newest_time_hold(
    world: World,
) -> None:
    kind = KINDS[1]
    row = [stored(reading(world, kind))]
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", "chore: later")
    later = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", later)
    receipt, request = unit(world.sha)
    stamp = json.loads(receipt)["envelope_timestamp"]
    other = [
        json.dumps({**json.loads(part), "envelope_timestamp": stamp}).encode()
        for part in unit(later, unit_id="lw-0000000000000002")
    ]
    outcome, linear = run(
        world, kind, row, runs=[(receipt, request), (other[0], other[1])]
    )
    assert_held(outcome, linear, "AC1 is open", "one time")


def test_late_redelivery_changes_nothing_an_older_tie_leaves_the_newest(
    world: World,
) -> None:
    kind = KINDS[1]
    row = [stored(reading(world, kind, check_run="lw-0000000000000003"))]
    older = unit(world.sha, hours=-0.9, unit_id="lw-0000000000000001")
    tie = unit(world.sha, hours=-0.9, unit_id="lw-0000000000000002", exit_code=1)
    newest = unit(world.sha, hours=-0.1, unit_id="lw-0000000000000003")
    outcome, linear = run(world, kind, row, runs=[older, tie, newest])
    assert_done(outcome, linear)


def test_joined_by_run_and_digest_a_recorded_run_names_the_check_run() -> None:
    from omnimarket.models.criterion_reading.model_recorded_check_run import (
        EnumRecordedRunReason,
        ModelRecordedRunAnswer,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
        with_recorded_runs,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models import (
        EnumCheckStatus,
        ModelCheckResult,
        ModelTicketEvidence,
    )

    command = "onex lab-work run --repo o/r -- pytest"
    check = ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.NOT_RUN,
        binds=("AC1",),
        lab_commands=(command,),
    )
    answer = ModelRecordedRunAnswer(
        evidence_id="c1",
        label="AC1",
        reason=EnumRecordedRunReason.ANSWERED,
        detail="exit 0",
        run="lw-1",
        repository="omnimarket",
        revision="c" * 40,
    )
    ev = ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=(answer,))
    (found,) = with_recorded_runs(ev).checks
    assert (found.run, found.revisions, found.words_digest) == (
        "lw-1",
        (("omnimarket", "c" * 40),),
        words_digest(command),
    )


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


def test_late_redelivery_changes_nothing_delivery_does_not_order(
    world: World, kind: Kind
) -> None:
    newer = reading(world, kind, verdict="not_met", read_at=at(3.5))
    rows = [stored(newer, 2), stored(reading(world, kind), 1)]
    outcome, linear = run(world, kind, rows)
    held(outcome, linear, kind, "verdict is not met")


@pytest.mark.parametrize("met_first", [True, False], ids=["met-first", "met-last"])
def test_late_redelivery_changes_nothing_one_stored_time_is_not_decided(
    world: World, kind: Kind, met_first: bool
) -> None:
    refused = reading(world, kind, verdict="not_met", read_at=at(3.5))
    earlier = stored(reading(world, kind, read_at=at(2.6)), 0)
    rows = [stored(reading(world, kind), 1), stored(refused, 1)]
    outcome, linear = run(world, kind, [earlier, *(rows if met_first else rows[::-1])])
    held(outcome, linear, kind, "stored at one time")


def test_late_redelivery_changes_nothing_without_a_stored_time_is_unread(
    world: World, kind: Kind
) -> None:
    row = json.dumps({"row": reading(world, kind)}).encode()
    outcome, linear = run(world, kind, [row])
    held(outcome, linear, kind, "readings could not be read")
