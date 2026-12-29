# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts the hourly report hands the first naming rule, checked through its own tick (OMN-28682).

Each case is a few invented rows. The counts per version and the count of merged changes without an owner tell who
owns each change.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from tests.nodes.first_naming_tick_harness import (
    MERGED_AT,
    NOW,
    Job,
    Pr,
    Run,
    before,
    run_tick,
    stamp,
)

pytestmark = pytest.mark.unit

CHANGE = "omnimarket#7"
#: The one standing ticket of the report's contract: its jobs are in no version.
STANDING = "OMN-17427"


def tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[Job],
    prs: list[Pr] | None,
) -> Run:
    run = run_tick(tmp_path, monkeypatch, jobs, prs)
    assert run.code == 0
    return run


def counts(run: Run) -> tuple[str, str, str]:
    merged = run.merged()
    return merged["control"], merged["1.1"], merged["2"]


def claims(lane: str, version: str, ago: float, pr: str = CHANGE) -> Job:
    return Job(lane=lane, version=version, claimed=before(ago), claim_pr=pr)


def test_first_naming_publication_a_job_that_names_nothing_at_its_claim_is_timed_by_its_hand_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane="early-claim",
            version="2",
            claimed=before(9000),
            handoffs=[(before(100), CHANGE)],
        ),
        claims("late-claim", "1.1", 500),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "1", "0")


def test_first_naming_publication_a_review_job_of_a_version_still_owns_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    review = claims("review", "2", 500)
    review.claim_extra = ["work-kind=review"]
    jobs = [review]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "1")


def test_first_naming_publication_a_repository_with_and_without_its_owner_is_one_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        claims("full", "2", 500, pr="OmniNode-ai/omnimarket#7"),
        claims("short", "1.1", 100),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "1")
    assert run.ownerless == "0"


def test_first_naming_publication_a_job_of_a_standing_ticket_owns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    standing = claims("standing", "2", 900)
    standing.ticket = STANDING
    jobs = [standing, claims("other", "1.1", 100)]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "1", "0")


def test_first_naming_publication_one_job_names_three_changes_each_at_its_own_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    three = Job(
        lane="three",
        version="2",
        claimed=before(1000),
        claim_pr="omnimarket#1",
        handoffs=[(before(800), "omnimarket#4"), (before(600), "omnimarket#2")],
        ended=before(200),
        end_pr="omnimarket#3",
    )
    jobs = [
        three,
        claims("after-one", "1.1", 999, pr="omnimarket#1"),
        claims("before-two", "1.1", 601, pr="omnimarket#2"),
        claims("after-three", "1.1", 199, pr="omnimarket#3"),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(1), Pr(2), Pr(3), Pr(4)])
    assert counts(run) == ("0", "1", "3")


def test_first_naming_publication_a_repeated_hand_off_keeps_the_earliest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane="twice",
            version="2",
            claimed=before(900),
            handoffs=[(before(500), CHANGE), (before(100), CHANGE)],
        ),
        claims("between", "1.1", 300),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "1")


def test_first_naming_publication_a_refused_closing_row_names_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane="refused",
            version="2",
            claimed=before(900),
            ended=before(500),
            end_pr=CHANGE,
            end_extra=["closes-CLAIM=2000-01-01T00:00:00Z"],
        ),
        claims("plain", "1.1", 100),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "1", "0")


def test_first_naming_publication_a_version_written_only_on_the_closing_row_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane="closing",
            claimed=before(900),
            ended=before(500),
            end_version="2",
            end_pr=CHANGE,
        ),
        claims("plain", "1.1", 100),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "1")


def test_first_naming_publication_the_claim_version_wins_over_the_closing_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = claims("two", "1.1", 900)
    both.ended, both.end_version = before(500), "2"
    jobs = [both]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "1", "0")


def test_first_naming_publication_without_a_watcher_file_reads_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [claims("two", "2", 500), claims("one", "1.1", 500)]
    run = tick(tmp_path, monkeypatch, jobs, None)
    assert counts(run) == ("unread", "unread", "unread")
    assert run.ownerless == "unread"


def test_first_naming_publication_a_watcher_with_no_such_change_counts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [claims("two", "2", 500), claims("one", "1.1", 500)]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(8)])
    assert counts(run) == ("0", "0", "0")
    assert run.ownerless == "0"


def test_first_naming_publication_only_a_confirmed_tied_merge_is_without_an_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        claims(f"{version}-{number}", version, 500, pr=f"omnimarket#{number}")
        for number in (1, 2, 3)
        for version in ("2", "1.1")
    ]
    prs = [
        Pr(1),
        Pr(2, merged=None),
        Pr(3, merged=NOW + timedelta(seconds=1)),
    ]
    run = tick(tmp_path, monkeypatch, jobs, prs)
    assert counts(run) == ("0", "0", "0")
    assert run.ownerless == "1"


def test_first_naming_publication_a_merge_or_a_naming_after_now_gives_no_credit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        claims("later-merge", "2", 500, pr="omnimarket#1"),
        Job(
            lane="later-naming",
            version="1.1",
            claimed=before(500),
            handoffs=[(NOW + timedelta(seconds=1), "omnimarket#2")],
        ),
    ]
    prs = [Pr(1, merged=NOW + timedelta(seconds=1)), Pr(2)]
    run = tick(tmp_path, monkeypatch, jobs, prs)
    assert counts(run) == ("0", "0", "0")


def test_first_naming_publication_a_change_named_after_its_merge_keeps_its_credit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane="after",
            version="2",
            claimed=MERGED_AT + timedelta(hours=1),
            claim_pr=CHANGE,
        )
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "1")


@pytest.mark.parametrize("in_merges", [True, False], ids=["both", "prs-only"])
def test_first_naming_publication_a_merge_counts_once_wherever_the_watcher_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_merges: bool
) -> None:
    jobs = [claims("two", "2", 500)]
    prs = [Pr(7, in_merges=in_merges, in_prs=True)]
    run = tick(tmp_path, monkeypatch, jobs, prs)
    assert counts(run) == ("0", "0", "1")


def test_first_naming_publication_an_earliest_tie_stays_without_an_owner_after_a_later_naming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        claims("two", "2", 500),
        claims("one", "1.1", 500),
        claims("later", "2", 100),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "0", "0")
    assert run.ownerless == "1"


def test_first_naming_publication_ready_stays_with_the_earliest_hand_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(
            lane=lane,
            version=version,
            claimed=before(claimed),
            handoffs=[(before(handed), CHANGE)],
            ended=before(10),
            check="READY",
        )
        for lane, version, claimed, handed in (
            ("two", "2", 900, 100),
            ("one", "1.1", 800, 700),
        )
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert run.figure("1.1", "ready_prs") == "1"
    assert run.figure("2", "ready_prs") == "0"


@pytest.mark.parametrize("duplicate_version", ["1.1", "2"])
def test_first_naming_publication_a_hand_off_is_the_still_open_claim_of_its_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, duplicate_version: str
) -> None:
    """A lane launched twice: the duplicate closes at once, and the first run hands the change over later."""

    def run_of(version: str, claimed: float, ended: float, pr: str) -> Job:
        return Job(
            lane="twice",
            version=version,
            claimed=before(claimed),
            ended=before(ended),
            end_pr=pr,
            end_extra=[f"closes-CLAIM={stamp(before(claimed))}"],
        )

    worker = run_of("2", 900, 100, CHANGE)
    worker.handoffs = [(before(300), CHANGE)]
    duplicate = run_of(duplicate_version, 800, 700, "")
    other = claims("other", "1.1", 200)
    run = tick(tmp_path, monkeypatch, [worker, duplicate, other], [Pr(7)])
    assert counts(run) == ("0", "0", "1")


def test_first_naming_publication_a_hand_off_after_every_claim_closed_is_the_latest_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        Job(lane="again", version="2", claimed=before(900), ended=before(800)),
        Job(
            lane="again",
            version="1.1",
            claimed=before(700),
            ended=before(600),
            handoffs=[(before(500), CHANGE)],
        ),
        claims("other", "2", 100),
    ]
    run = tick(tmp_path, monkeypatch, jobs, [Pr(7)])
    assert counts(run) == ("0", "1", "0")
