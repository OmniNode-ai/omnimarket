# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A waiting run is freed and a cancelled run at the live head is started again (OMN-28167).

Two recorded cases of 2027-01-01. omnimarket#9961: run 53202423110 stood pending
behind run 53201871819 of the same change for more than twelve minutes, although
the older run's test jobs had already been cancelled. omnimarket#9964: a rerun of
an old head's run cancelled the live head's run and kept its place.
"""

from __future__ import annotations

import urllib.parse
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.handlers.handler_superseded_run_cancel import (
    HandlerSupersededRunCancel,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models import (
    ModelSupersededRunSweepRequest,
    ModelSupersededRunSweepResult,
)

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_OLD = "ab5b7ca3" + "0" * 32
_LIVE = "69f71f4e" + "0" * 32
_HEAD_9961 = "e4ce81cd" + "0" * 32
_HOLDER, _WAITING = 53201871819, 53202423110
_CI = 7


def _run(
    run_id: int,
    *,
    sha: str,
    status: str,
    created: str,
    pr: int = 9961,
    workflow: int = _CI,
    conclusion: str | None = None,
    attempt: int = 1,
    started: str | None = None,
    event: str = "pull_request",
) -> dict[str, object]:
    return {
        "id": run_id,
        "name": "CI",
        "workflow_id": workflow,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "head_sha": sha,
        "head_branch": "feature/x",
        "created_at": created,
        "run_started_at": started or created,
        "run_attempt": attempt,
        "pull_requests": [{"number": pr}],
    }


class _Github:
    """Serves every read from one list of runs and records every write as (run id, verb)."""

    def __init__(
        self,
        runs: list[dict[str, object]],
        heads: dict[int, str],
        *,
        refuse: dict[str, int] | None = None,
    ) -> None:
        self.runs = runs
        self.heads = heads
        self.refuse = refuse or {}
        self.state = "open"
        self.writes: list[tuple[int, str]] = []

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        url = urllib.parse.urlparse(request.path)
        if request.method == "POST":
            run_id, verb = url.path.split("/")[-2:]
            self.writes.append((int(run_id), verb))
            status = self.refuse.get(verb, 202 if "cancel" in verb else 201)
            return ModelGithubHttpResponse(status=status, headers={}, body=None)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if "/pulls/" in url.path:
            number = int(url.path.rsplit("/", 1)[-1])
            return ModelGithubHttpResponse(
                status=self.refuse.get("pulls", 200),
                headers={},
                body={"state": self.state, "head": {"sha": self.heads[number]}},
            )
        served = self.runs
        if "head_sha" in query:
            served = [r for r in served if r["head_sha"] == query["head_sha"]]
        if "status" in query:
            served = [
                r for r in served if query["status"] in (r["status"], r["conclusion"])
            ]
        return ModelGithubHttpResponse(
            status=200, headers={}, body={"workflow_runs": served}
        )


async def _sweep(
    github: _Github, now: str, *, dry_run: bool = False
) -> ModelSupersededRunSweepResult:
    at = datetime.fromisoformat(now).astimezone(UTC)
    return await HandlerSupersededRunCancel(transport=github, clock=lambda: at).handle(
        ModelSupersededRunSweepRequest(
            correlation_id=UUID("00000000-0000-4000-a000-000000028167"),
            repo=_REPO,
            dry_run=dry_run,
        )
    )


def _case_9961() -> _Github:
    return _Github(
        [
            _run(
                _HOLDER,
                sha=_HEAD_9961,
                status="in_progress",
                created="2027-01-01T21:29:00Z",
            ),
            _run(
                _WAITING,
                sha=_HEAD_9961,
                status="pending",
                created="2027-01-01T21:30:02Z",
            ),
        ],
        {9961: _HEAD_9961},
    )


# --- a run that waits behind an older run of the same change --------------------


async def test_a_run_waiting_over_five_minutes_is_freed_by_a_cancel_of_the_older_run() -> (
    None
):
    github = _case_9961()
    result = await _sweep(github, "2027-01-01T21:35:30Z")
    assert github.writes == [(_HOLDER, "cancel")]
    (event,) = result.cancelled
    assert (event.run_id, event.reason.value, event.forced) == (
        _HOLDER,
        "held_newer_run",
        False,
    )


async def test_an_older_run_a_cancel_did_not_end_is_cancelled_by_force() -> None:
    github = _case_9961()
    result = await _sweep(github, "2027-01-01T21:40:30Z")
    assert github.writes == [(_HOLDER, "force-cancel")]
    assert result.cancelled[0].forced is True


async def test_a_run_waiting_under_five_minutes_is_left_alone() -> None:
    github = _case_9961()
    assert (await _sweep(github, "2027-01-01T21:34:30Z")).cancelled == ()
    assert github.writes == []


@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"workflow": 8}, id="another-workflow"),
        pytest.param({"pr": 9999}, id="another-change"),
        pytest.param({"created": "2027-01-01T21:31:00Z"}, id="a-newer-run"),
        pytest.param({"event": "push"}, id="not-a-pull-request-run"),
    ],
)
async def test_only_an_older_run_of_the_same_workflow_and_change_is_ended(
    other: dict[str, Any],
) -> None:
    fields: dict[str, Any] = {
        "sha": _HEAD_9961,
        "status": "in_progress",
        "created": "2027-01-01T21:29:00Z",
        **other,
    }
    waiting = _case_9961().runs[1]
    github = _Github([_run(1, **fields), waiting], {9961: _HEAD_9961})
    await _sweep(github, "2027-01-01T21:50:00Z")
    assert github.writes == []


async def test_a_pending_run_at_the_live_head_shows_the_old_heads_run_is_superseded() -> (
    None
):
    """The live run waits, so it is in neither the queued nor the in-progress list."""
    github = _Github(
        [
            _run(
                1,
                sha=_OLD,
                status="in_progress",
                created="2027-01-01T20:10:00Z",
                started="2027-01-01T21:28:20Z",
                pr=9964,
            ),
            _run(
                2,
                sha=_LIVE,
                status="pending",
                created="2027-01-01T21:28:30Z",
                pr=9964,
            ),
        ],
        {9964: _LIVE},
    )
    result = await _sweep(github, "2027-01-01T21:29:00Z")
    assert github.writes == [(1, "cancel")]
    assert result.cancelled[0].reason.value == "pr_head_moved"


async def test_a_rerun_waits_from_its_own_start_not_from_the_runs_creation() -> None:
    github = _case_9961()
    github.runs[1]["created_at"] = "2027-01-01T21:29:30Z"
    github.runs[1]["run_started_at"] = "2027-01-01T21:39:00Z"
    await _sweep(github, "2027-01-01T21:40:00Z")
    assert github.writes == []


# --- a cancelled run at the live head -------------------------------------------


def _case_9964(**live: Any) -> _Github:
    """The old head's run, started again at 21:28Z, cancelled the live head's run."""
    fields: dict[str, Any] = {
        "sha": _LIVE,
        "status": "completed",
        "conclusion": "cancelled",
        "created": "2027-01-01T21:15:00Z",
        "pr": 9964,
        **live,
    }
    return _Github(
        [
            _run(
                1,
                sha=_OLD,
                status="in_progress",
                created="2027-01-01T20:10:00Z",
                started="2027-01-01T21:28:20Z",
                attempt=2,
                pr=9964,
            ),
            _run(2, **fields),
        ],
        {9964: _LIVE},
    )


async def test_the_cancelled_live_run_is_started_again_after_the_old_heads_run_is_cancelled() -> (
    None
):
    github = _case_9964()
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert github.writes == [(1, "cancel"), (2, "rerun-failed-jobs")]
    (row,) = result.restarted
    assert (row.run_id, row.pr_number, row.head_sha) == (2, 9964, _LIVE)


async def test_a_cancelled_run_with_no_job_to_repeat_is_started_whole() -> None:
    github = _case_9964()
    github.refuse = {"rerun-failed-jobs": 403}
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert github.writes[1:] == [(2, "rerun-failed-jobs"), (2, "rerun")]
    assert [r.run_id for r in result.restarted] == [2]


async def test_a_refused_start_is_reported_and_not_counted_as_started() -> None:
    github = _case_9964()
    github.refuse = {"rerun-failed-jobs": 403, "rerun": 403}
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert result.restarted == ()
    assert [(s.run_id, s.http_status) for s in result.not_restarted] == [(2, 403)]


@pytest.mark.parametrize(
    "live",
    [
        pytest.param({"sha": "c" * 40}, id="at-a-head-that-is-not-live"),
        pytest.param({"attempt": 3}, id="attempts-spent"),
        pytest.param({"conclusion": "failure"}, id="failed-not-cancelled"),
        pytest.param({"event": "push"}, id="not-a-pull-request-run"),
    ],
)
async def test_no_other_run_is_started(live: dict[str, Any]) -> None:
    github = _case_9964(**live)
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert result.restarted == ()
    assert [w for w in github.writes if "rerun" in w[1]] == []


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("in_progress", None), ("pending", None), ("completed", "success")],
)
async def test_a_cancelled_run_with_a_newer_run_at_its_head_is_not_started(
    status: str, conclusion: str | None
) -> None:
    github = _case_9964()
    github.runs.append(
        _run(
            3,
            sha=_LIVE,
            status=status,
            conclusion=conclusion,
            created="2027-01-01T21:29:00Z",
            pr=9964,
        )
    )
    assert (await _sweep(github, "2027-01-01T21:30:00Z")).restarted == ()


async def test_a_cancelled_run_is_not_started_over_a_live_run_at_the_same_head() -> (
    None
):
    github = _case_9964()
    github.runs[0]["head_sha"] = _LIVE
    assert (await _sweep(github, "2027-01-01T21:30:00Z")).restarted == ()
    assert github.writes == []


async def test_a_cancelled_run_of_a_closed_change_is_not_started() -> None:
    github = _case_9964()
    github.state = "closed"
    assert (await _sweep(github, "2027-01-01T21:30:00Z")).restarted == ()


async def test_unread_live_heads_start_nothing_and_are_named() -> None:
    github = _case_9964()
    github.refuse = {"pulls": 502}
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert result.restarted == ()
    assert result.read_error is None
    assert "502" in (result.restart_read_error or "")


async def test_a_dry_run_names_both_and_writes_nothing() -> None:
    github = _case_9964()
    result = await _sweep(github, "2027-01-01T21:30:00Z", dry_run=True)
    assert github.writes == []
    assert [e.run_id for e in result.cancelled] == [1]
    assert [r.run_id for r in result.restarted] == [2]


async def test_one_sweep_reads_a_bounded_number_of_changes() -> None:
    runs = [
        _run(
            n,
            sha=f"{n:040x}",
            status="completed",
            conclusion="cancelled",
            created=f"2027-01-01T20:{n:02d}:00Z",
            pr=n,
        )
        for n in range(1, 31)
    ]
    github = _Github(runs, {n: f"{n:040x}" for n in range(1, 31)})
    result = await _sweep(github, "2027-01-01T21:30:00Z")
    assert [r.pr_number for r in result.restarted] == list(range(30, 10, -1))
