# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass's read of a dropped merge group fills the failed test and the pull requests ahead (OMN-27679).

The runs and jobs are those of two recorded merge groups, one built on the other, that failed the same job. The failed
test lines are from another recorded job, because the recorded groups' own logs name no failed test.
"""

from __future__ import annotations

import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_landing_green_requeue_compute.handlers.handler_landing_green_requeue import (
    HandlerLandingGreenRequeue,
)
from omnimarket.nodes.node_landing_green_requeue_compute.models.model_landing_green_requeue import (
    ModelLandingGreenRequeueRequest,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.handlers.handler_landing_queue_drop_read import (
    GITHUB_PROTOCOL,
    HandlerLandingQueueDropRead,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.models.model_landing_queue_drop_read import (
    ModelLandingQueueDropReadRequest,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.runtime_landing_queue_drop_read import (
    read_limits,
    run_once,
)

pytestmark = pytest.mark.unit

RECORDED = json.loads(
    (
        Path(__file__).parent
        / "fixtures/landing_queue_drop/dropped_group_omnimarket.json"
    ).read_text(encoding="utf-8")
)
FIRST_FAILED = (
    "tests/unit/nodes/node_lane_github_read_guard_effect/test_bare_gh_route.py::"
    "test_subagent_start_block_does_not_send_lanes_to_bare_gh_writes"
)
AHEAD = "omnimarket#5764"
FOLLOWER = "omnimarket#5763"
TEST_JOBS = (130053463641, 130053414165)


class RecordedGithub:
    """Answers the run list, a run's jobs and a job's log from the recording."""

    def __init__(self, log: list[str], *, run_list_status: int = 200) -> None:
        self.log = log
        self.run_list_status = run_list_status
        self.requests: list[str] = []

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.requests.append(request.path)
        jobs = re.search(r"/actions/runs/(\d+)/jobs", request.path)
        if jobs:
            body: dict[str, object] = {"jobs": RECORDED["jobs"].get(jobs[1], [])}
            return ModelGithubHttpResponse(status=200, headers={}, body=body)
        newest_first = sorted(
            RECORDED["runs"], key=lambda r: str(r["created_at"]), reverse=True
        )
        return ModelGithubHttpResponse(
            status=self.run_list_status,
            headers={},
            body={"workflow_runs": newest_first},
        )

    def send_bytes_sync(
        self,
        request: ModelGithubHttpRequest,
        *,
        limit: int,
        keep: Literal["head", "tail"],
    ) -> ModelGithubBytesResponse:
        self.requests.append(request.path)
        job = int(request.path.split("/jobs/")[1].split("/")[0])
        lines = self.log if job in TEST_JOBS else []
        content = "\n".join(
            f"2026-11-10T19:19:0{i % 10}.0000000Z {line}"
            for i, line in enumerate(lines)
        ).encode()
        return ModelGithubBytesResponse(
            status=200,
            headers={},
            content=content[-limit:],
            total_bytes=len(content),
            over_limit=False,
            keep=keep,
        )


class RecordedContainer:
    """The part of the container the handler uses, over the recorded answers."""

    def __init__(self, github: RecordedGithub) -> None:
        self.github = github
        self.limits = read_limits()

    def get_service(self, protocol_type: object) -> RecordedContainer:
        assert protocol_type is GITHUB_PROTOCOL
        return self

    def for_repository(self, repository: str) -> RecordedGithub:
        assert repository.startswith("OmniNode-ai/")
        return self.github


def _dropped(number: int, run_id: int) -> dict[str, Any]:
    run = next(r for r in RECORDED["runs"] if r["id"] == run_id)
    return {
        "head": f"{number:040x}",
        "state": "OPEN",
        "rollup": "SUCCESS",
        "mergeable": "MERGEABLE",
        "merge_state": "CLEAN",
        "queue_rejected": True,
        "queue_ejected_at": run["updated_at"],
    }


def _live() -> dict[str, Any]:
    return {
        AHEAD: _dropped(5764, 42879814429),
        FOLLOWER: _dropped(5763, 42879817165),
    }


def _read(github: RecordedGithub, live: dict[str, Any]) -> Any:
    return HandlerLandingQueueDropRead(
        cast(ModelONEXContainer, RecordedContainer(github))
    ).handle(
        ModelLandingQueueDropReadRequest(
            correlation_id=uuid.uuid4(), live=live, bases=dict.fromkeys(live, "dev")
        )
    )


def _requeue(live: dict[str, Any]) -> Any:
    return HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate(
            {"live": live, "now": "2026-11-10T21:00:00Z"}
        )
    )


def test_a_recorded_dropped_group_fills_the_failed_test_and_the_chain_ahead() -> None:
    result = _read(RecordedGithub(RECORDED["failed_log_lines"]), _live())

    assert result.live[AHEAD]["queue_failed_test"] == FIRST_FAILED
    assert result.live[FOLLOWER]["queue_failed_test"] == FIRST_FAILED
    assert result.live[FOLLOWER]["queue_group_ahead"][0] == AHEAD
    assert FOLLOWER not in result.live[AHEAD]["queue_group_ahead"]
    assert result.unread == {}


def test_the_filled_reads_make_the_node_refuse_on_the_real_drop() -> None:
    result = _read(RecordedGithub(RECORDED["failed_log_lines"]), _live())

    decided = _requeue(result.live)

    refused = [r for r in decided.rows if r["outcome"] == "shared_failure"]
    assert [r["subject"] for r in refused] == [f"OmniNode-ai/{AHEAD}"]
    assert refused[0]["failed_test"] == FIRST_FAILED
    assert decided.green_readmit == frozenset({FOLLOWER})


def test_without_the_read_the_node_readmits_both() -> None:
    assert _requeue(_live()).green_readmit == frozenset({AHEAD, FOLLOWER})


def test_a_recorded_log_that_names_no_failed_test_reads_unread() -> None:
    result = _read(RecordedGithub(RECORDED["log_without_failed_line"]), _live())

    assert "queue_failed_test" not in result.live[FOLLOWER]
    assert result.unread[FOLLOWER] == "no failed test line in the group's failed jobs"


def test_an_unreadable_run_list_is_reported_and_fills_nothing() -> None:
    result = _read(
        RecordedGithub(RECORDED["failed_log_lines"], run_list_status=502), _live()
    )

    assert "queue_failed_test" not in result.live[AHEAD]
    assert result.unread[AHEAD] == "run list read answered 502"


def test_the_runtime_module_reads_one_request_and_prints_the_filled_reads() -> None:
    github = RecordedGithub(RECORDED["failed_log_lines"])
    request = {
        "correlation_id": str(uuid.uuid4()),
        "live": _live(),
        "bases": dict.fromkeys(_live(), "dev"),
    }
    out = io.StringIO()

    code = run_once(io.StringIO(json.dumps(request)), out, RecordedContainer(github))

    assert code == 0
    filled = json.loads(out.getvalue())["live"]
    assert filled[FOLLOWER]["queue_failed_test"] == FIRST_FAILED


def test_a_head_the_queue_did_not_drop_costs_no_read() -> None:
    github = RecordedGithub(RECORDED["failed_log_lines"])
    live = {AHEAD: _dropped(5764, 42879814429) | {"queue_rejected": False}, "x#1": None}

    result = _read(github, live)

    assert result.live == live
    assert github.requests == []
