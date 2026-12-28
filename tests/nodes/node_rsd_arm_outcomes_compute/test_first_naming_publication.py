# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The written report and the hourly row show the corrected counts and the changes without an owner (OMN-28682).

Two publications through the hourly tick, over invented rows. Each version has forty ready pull requests, the number
the verdict needs. Each job takes sixty minutes.

The verdict turns: five more merged changes are claimed first by a version 2 job, which names them on its closing row,
while a version 1.1 job names them in its claim 82 seconds after. Counted by claim order, version 2 has 45 merged
changes (60.0 minutes each) against 40 for 1.1 (67.5), and is kept. Counted by naming, version 2 has 40 (67.5) against
45 for 1.1 (60.0): 67.5 is more than ten percent above 60.0, so it is dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import pytest

from tests.nodes.first_naming_tick_harness import Job, Pr, Run, before, run_tick

pytestmark = pytest.mark.unit

HOUR = timedelta(hours=1)
CLAIM_GAP = timedelta(seconds=82)


def ready_jobs(version: str, first_pr: int, count: int = 40) -> list[Job]:
    jobs = []
    for index in range(count):
        number = first_pr + index
        claimed = before(90000) + timedelta(minutes=index)
        jobs.append(
            Job(
                lane=f"ready-{number}",
                version=version,
                claimed=claimed,
                ended=claimed + HOUR,
                check="READY",
                end_pr=f"omnimarket#{number}",
            )
        )
    return jobs


def later_fixes(first_pr: int, count: int) -> list[Job]:
    """A job of no version on a handed-over pull request within a day: that pull request came back."""
    return [
        Job(
            lane=f"fix-{first_pr + index}",
            claimed=before(80000),
            claim_pr=f"omnimarket#{first_pr + index}",
        )
        for index in range(count)
    ]


def shared(number: int) -> list[Job]:
    claimed = before(40000) + timedelta(minutes=number % 100)
    change = f"omnimarket#{number}"
    return [
        Job(
            lane=f"closes-{number}",
            version="2",
            claimed=claimed,
            ended=claimed + HOUR,
            end_pr=change,
        ),
        Job(
            lane=f"claims-{number}",
            version="1.1",
            claimed=claimed + CLAIM_GAP,
            claim_pr=change,
            ended=claimed + CLAIM_GAP + HOUR,
        ),
    ]


def merged(numbers: Sequence[int]) -> list[Pr]:
    return [Pr(number) for number in numbers]


def shows(run: Run, verdict: str, counts: dict[str, str], ownerless: str) -> None:
    """The written report, the printed lines and the appended row carry the same answer."""
    assert run.code == 0
    assert run.report == run.printed
    assert run.merged() == counts
    assert run.verdict == verdict
    assert run.ownerless == ownerless
    standup = "\n".join(run.standup())
    assert f"verdict={verdict}" in standup
    assert f"merged_without_owner={ownerless}" in standup
    assert run.rows[0].count("merged_without_owner=") == 1
    for version, count in counts.items():
        assert f"rsd={version} " in standup
        assert f"merged_prs={count}" in standup


def test_publication_of_the_corrected_owner_turns_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        *ready_jobs("1.1", 1000),
        *ready_jobs("2", 2000),
        *later_fixes(1000, 20),
        *(job for number in range(3000, 3005) for job in shared(number)),
    ]
    prs = merged([*range(1000, 1040), *range(2000, 2040), *range(3000, 3005)])
    run = run_tick(tmp_path, monkeypatch, jobs, prs)
    shows(run, "drop-2", {"control": "0", "1.1": "45", "2": "40"}, "0")


def test_publication_after_a_version_loses_its_last_merge_states_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [
        *ready_jobs("1.1", 1000),
        *ready_jobs("2", 2000),
        *later_fixes(1000, 20),
        *shared(3000),
    ]
    prs = [
        *merged(range(1000, 1040)),
        *(Pr(number, merged=None) for number in range(2000, 2040)),
        Pr(3000),
    ]
    run = run_tick(tmp_path, monkeypatch, jobs, prs)
    shows(run, "none", {"control": "0", "1.1": "41", "2": "0"}, "0")
