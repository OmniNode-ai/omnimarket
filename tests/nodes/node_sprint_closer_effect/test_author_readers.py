# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer as its own start builds it reads who authored a change (OMN-28563).

Every case drives ``run_ticket`` over ``live_sources``. Only the outside is replaced: the ledger rows, the
pull request comments the gateway answers, and the stores of readings and claims.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import GatewayReadError
from omnimarket.models.model_github_gateway_io import ModelPrComment, ModelPrTextResult
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_author_reads as author_reads,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    TICKET,
    Dod,
    Linear,
    World,
    _git,
    assert_done,
    assert_held,
    needs_lab,
    stored_rows,
    watcher_pr,
    work_record,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_second_reader import (
    UNREADABLE,
    commit_contract,
    lab_run,
    reading,
)

pytestmark = pytest.mark.unit

AUTHOR = "Onex-Lane: author-lane"
READER = "Onex-Lane: reader-lane"
SUBJECT = f"fix({TICKET}): the work (#7)"


def stamp(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def terminal(*cells: str, lane: str = "reader-lane", ticket: str = TICKET) -> str:
    return " | ".join(
        (stamp(3), "TERMINAL", f"lane={lane}", f"ticket={ticket}", *cells, "done")
    )


class Outside:
    """What the closer reads from outside: ledger rows and the comments of each pull request."""

    def __init__(self) -> None:
        self.rows: list[str] = [terminal("run=run-reader", "outcome=done")]
        self.comments: dict[int, list[str]] = {}
        self.ledger_broken = False
        self.comments_broken = False
        self.truncated = False
        self.ledger_reads = 0

    def read_history_rows(self, reader: str, since: datetime, **_: Any) -> Any:
        self.ledger_reads += 1
        if self.ledger_broken:
            raise ConnectionError("ledger refused")
        return tuple(self.rows)

    def read_over_bus(self, request: Any, **_: Any) -> ModelPrTextResult:
        if self.comments_broken:
            raise GatewayReadError("no answer")
        assert request.repo == "OmniNode-ai/omnimarket"
        bodies = self.comments.get(request.pr_number, [])
        return ModelPrTextResult(
            repo=request.repo,
            pr_number=request.pr_number,
            title="t",
            body="",
            body_truncated=False,
            state="closed",
            is_draft=False,
            merged=True,
            author="app",
            head_ref="h",
            head_sha="0" * 40,
            base_ref="dev",
            total_count=len(bodies),
            truncated=self.truncated,
            comments=[
                ModelPrComment(
                    id=number,
                    author="app",
                    created_at="2026-12-20T00:00:00Z",
                    updated_at="2026-12-20T00:00:00Z",
                    body=body,
                    body_truncated=False,
                )
                for number, body in enumerate(bodies, start=1)
            ],
        )


def rewrite_merge(world: World, message: str) -> None:
    """Give the one merged commit ``message``."""
    _git(world.clone, "commit", "-q", "--amend", "--allow-empty", "-m", message)
    world.sha = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", world.sha)


def add_merge(world: World, message: str) -> None:
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", message)
    world.sha = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", world.sha)


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch) -> Outside:
    seen = Outside()
    monkeypatch.setattr(author_reads, "read_history_rows", seen.read_history_rows)
    monkeypatch.setattr(runtime_sprint_closer, "read_over_bus", seen.read_over_bus)
    monkeypatch.setattr(
        recorded,
        "load_store_setting",
        lambda _id, model: model(recorded_run_max_age_s=86400),
    )
    monkeypatch.setattr(
        sprint_closer_sources,
        "load_store_setting",
        lambda _id, model: model(authorship_read_max_age_s=86400),
    )
    return seen


@pytest.fixture
def world(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path, monkeypatch)
    rewrite_merge(built, f"{SUBJECT}\n\n{AUTHOR}")
    return built


def run(
    world: World, change: Callable[[Any], None] | None = None
) -> tuple[ModelTicketOutcome, Linear]:
    commit_contract(world)
    linear = Linear(UNREADABLE)
    dod = Dod(world.sha)
    needs_lab(dod)
    sources = world.sources(linear, dod=dod)
    lab_run(sources, world.sha)
    row = reading(world, UNREADABLE)
    sources.criterion_readings = lambda: stored_rows([row])
    sources.work_record = work_record
    if change is not None:
        change(sources)
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=("Owner",),
        actor="test (none)",
        dry_run=False,
    )
    return sources.run_ticket(plan, TICKET), linear


def held(world: World, *named: str, change: Any = None) -> None:
    outcome, linear = run(world, change)
    assert_held(outcome, linear, "AC1 is open", *named)


def done(world: World) -> None:
    outcome, linear = run(world)
    assert_done(outcome, linear)


def test_the_closer_as_it_starts_reads_who_authored(world: World) -> None:
    built = runtime_sprint_closer.live_sources(world.home)
    assert isinstance(built.authorship_record, author_reads.SprintCloserAuthorReads)
    assert built.authorship_record._pr_text_read is runtime_sprint_closer.read_over_bus


def test_an_honest_complete_reading_is_accepted(world: World, outside: Outside) -> None:
    done(world)


def test_a_commit_of_the_reader_in_the_change(world: World, outside: Outside) -> None:
    rewrite_merge(world, f"{SUBJECT}\n\n* one\n\n{READER}\n\n* two\n\n{AUTHOR}")
    held(world, "the reader is an author")


def test_a_commit_that_names_nobody(world: World, outside: Outside) -> None:
    rewrite_merge(world, f"{SUBJECT}\n\n* one\n\n* two\n\n{AUTHOR}")
    held(world, "not read: change_committers")


def test_a_commit_named_only_by_a_code_session_names_nobody(
    world: World, outside: Outside
) -> None:
    link = "Claude-Session: https://claude.ai/code/session_01x"
    rewrite_merge(world, f"{SUBJECT}\n\n{link}")
    held(world, "not read: change_committers")


def test_the_second_merged_change_is_examined(world: World, outside: Outside) -> None:
    add_merge(world, f"fix({TICKET}): more (#8)\n\n{READER}")
    world.watcher(
        watcher_pr(7, "MERGED", f"fix({TICKET}): the work"),
        watcher_pr(8, "MERGED", f"fix({TICKET}): more"),
    )
    held(world, "the reader is an author")


def test_each_commit_of_a_merge_commit_is_examined(
    world: World, outside: Outside
) -> None:
    base = world.sha
    _git(world.clone, "checkout", "-q", "-b", "work")
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", f"one\n\n{READER}")
    _git(world.clone, "commit", "-q", "--allow-empty", "-m", f"two\n\n{AUTHOR}")
    _git(world.clone, "checkout", "-q", "-B", "base", base)
    _git(
        world.clone,
        "merge",
        "-q",
        "--no-ff",
        "work",
        "-m",
        f"fix({TICKET}): merged (#8)\n\n{AUTHOR}",
    )
    world.sha = _git(world.clone, "rev-parse", "HEAD")
    _git(world.clone, "update-ref", "refs/remotes/origin/dev", world.sha)
    held(world, "the reader is an author")


@pytest.mark.parametrize(
    "comment",
    [
        "actor: reader-lane (a model)\n\nVerdict: AC1 met",
        "Verdict: AC1 met, lane=reader-lane",
        "Checked at head, run=run-reader.",
    ],
)
def test_a_verdict_comment_by_the_reader(
    world: World, outside: Outside, comment: str
) -> None:
    outside.comments = {7: [comment]}
    held(world, "the reader is an author")


def test_comments_of_another_worker_hold_nothing(
    world: World, outside: Outside
) -> None:
    outside.comments = {7: ["actor: other-lane (a model)\n\nVerdict: AC1 met"]}
    done(world)


def test_comments_unreadable(world: World, outside: Outside) -> None:
    outside.comments_broken = True
    held(world, "not read: verdict_commenters")


def test_comments_truncated(world: World, outside: Outside) -> None:
    outside.truncated = True
    held(world, "not read: verdict_commenters")


def test_a_change_without_a_pull_request_has_unread_comments(
    world: World, outside: Outside
) -> None:
    add_merge(world, f"fix({TICKET}): pushed by hand\n\n{AUTHOR}")
    held(world, "not read: verdict_commenters")


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [("run=run-other",)],
        [("run=run-reader", "ticket=OMN-2")],
    ],
    ids=["missing", "same-lane-other-run", "two-tickets"],
)
def test_the_closing_row_is_not_shown(
    world: World, outside: Outside, rows: list[tuple[str, ...]]
) -> None:
    outside.rows = [terminal(*cells) for cells in rows]
    held(world, "no closing row of the reader")


@pytest.mark.parametrize("cell", ["head=abc1234", "pushed=abc1234"])
def test_the_closing_row_names_a_pushed_head(
    world: World, outside: Outside, cell: str
) -> None:
    outside.rows = [terminal("run=run-reader", cell)]
    held(world, "the reader is an author")


def test_two_closing_rows_that_disagree(world: World, outside: Outside) -> None:
    outside.rows = [
        terminal("run=run-reader"),
        terminal("run=run-reader", "head=abc1234"),
    ]
    held(world, "the reader is an author")


def test_the_closing_row_finds_its_run_through_the_claim_it_closes(
    world: World, outside: Outside
) -> None:
    opened = stamp(1)
    claim = f"{opened} | CLAIM | lane=reader-lane | ticket={TICKET} | run=run-reader"
    outside.rows = [claim, terminal(f"closes-CLAIM={opened}")]
    done(world)


def test_the_ledger_unreadable(world: World, outside: Outside) -> None:
    outside.ledger_broken = True
    held(world, "not read: reader_closing_row")


def test_a_source_read_before_the_last_merge(world: World, outside: Outside) -> None:
    def early(sources: Any) -> None:
        sources.authorship_record.clock = lambda: datetime.now(UTC) - timedelta(days=1)

    held(world, "not read:", "change_committers", change=early)


def test_the_ledger_window_is_read_once_for_two_tickets_passes(
    world: World, outside: Outside
) -> None:
    built = runtime_sprint_closer.live_sources(world.home)
    reads = built.authorship_record
    assert isinstance(reads, author_reads.SprintCloserAuthorReads)
    since = datetime.now(UTC) - timedelta(hours=1)
    reads.window(since, not_before=since)
    reads.window(since, not_before=since)
    assert outside.ledger_reads == 1
    reads.window(since, not_before=datetime.now(UTC) + timedelta(seconds=1))
    assert outside.ledger_reads == 2


@pytest.mark.parametrize(
    ("message", "names", "complete"),
    [
        ("s (#1)\n\nbody\n\nOnex-Lane: a\nOnex-Session: s1", {"a", "s1"}, True),
        ("s (#1)\n\nbody", set(), False),
        ("s\n\n* one\n\nOnex-Lane: a\n\n* two\n\nOnex-Run: r2", {"a", "r2"}, True),
        ("s\n\n* one\n\n* two\n\nOnex-Lane: a", {"a"}, False),
        ("s\n\n* one\n\nOnex-Lane: a\n\n* two", {"a"}, False),
        (
            "s\n\nOnex-Lane: a\n\nClaude-Session: https://x/code/session_9",
            {"a", "session_9"},
            True,
        ),
        ("s\n\nClaude-Session: https://x/code/session_9", {"session_9"}, False),
        ("s\n\nprose names Onex-Lane: a inside a line", set(), False),
    ],
)
def test_commit_names(message: str, names: set[str], complete: bool) -> None:
    found, whole = author_reads.commit_names(message)
    assert set(found) == names
    assert whole is complete
