# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the merge group that dropped a head, for the green requeue node (OMN-27679).

For each open head the merge queue removed, the ejecting group is the pull request's newest group branch
(``gh-readonly-queue/<base>/pr-<n>-<base sha>``) created at or before the removal with a failed run. Its first failed
test is the earliest failed test line in the logs of its failed jobs. A group is built on the group ahead of it, so
the pull requests ahead are found by following the base sha in the branch name to the group whose head commit it is.
The chain can name a pull request that has merged since; the requeue node keeps marks for open ones only, so that
changes nothing there. A read that fails or names no failed test fills nothing and says why. When a GitHub read
failed and no drop was filled, the result names the cause, so it leaves on the contract's failed topic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal, Protocol

from omnibase_core.container import ModelONEXContainer

from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    job_log_request,
    run_jobs_request,
    workflow_runs_request,
)
from omnimarket.github_landing.github_landing_transport import (
    GithubLandingTransportError,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.models.model_landing_queue_drop_read import (
    ModelLandingQueueDropReadRequest,
    ModelLandingQueueDropReadResult,
    ModelQueueDropReadLimits,
)

OWNER = "OmniNode-ai"
_BRANCH_PREFIX = "gh-readonly-queue/"
_EJECTING = frozenset({"failure", "timed_out", "cancelled"})
_FAILED_JOB = frozenset({"failure", "timed_out"})
_SUMMARY_JOB = "ci summary"
_LOG_TAIL_BYTES = 8 * 1024 * 1024

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_NODE_ID = r"[^\s:]+\.py::[^\s\[]+(?:\[.*?\])?"
# The short summary's "FAILED <id> - why", and verbose mode's "<id> FAILED [ 19%]".
_FAILED_LINE = re.compile(
    rf"^(?P<at>\S+Z) (?:\[gw\d+\] \[\s*\d+%\] )?"
    rf"(?:FAILED (?P<summary>{_NODE_ID})(?= - |\s*$)|(?P<verbose>{_NODE_ID}) FAILED\b)"
)


class ProtocolQueueDropTransport(Protocol):
    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse: ...

    def send_bytes_sync(
        self,
        request: ModelGithubHttpRequest,
        *,
        limit: int,
        keep: Literal["head", "tail"],
    ) -> ModelGithubBytesResponse: ...


class ProtocolQueueDropGithub(Protocol):
    """The container's service: the contract's read limits and a GitHub read transport for one repository."""

    limits: ModelQueueDropReadLimits

    def for_repository(self, repository: str) -> ProtocolQueueDropTransport: ...


GITHUB_PROTOCOL: type[Any] = ProtocolQueueDropGithub


class _UnreadError(Exception):
    """Internal: a drop could not be read; the message is the reason."""


class _ReadFailedError(_UnreadError):
    """Internal: GitHub refused a read, as opposed to a read that found no failed test."""


def first_failed_line(log: str) -> tuple[str, str] | None:
    """``(timestamp, test id)`` of the first failed test line of one job log."""
    for line in log.splitlines():
        found = _FAILED_LINE.match(_ANSI.sub("", line))
        if found:
            return found["at"], found["summary"] or found["verbose"]
    return None


def ejecting_group(
    runs: Sequence[dict[str, Any]], base: str, number: str, removed_at: str
) -> list[dict[str, Any]]:
    """The failed runs of the newest group branch of ``number`` created at or before the removal."""
    prefix = f"{_BRANCH_PREFIX}{base}/pr-{number}-"
    failed = [
        r
        for r in runs
        if str(r.get("head_branch") or "").startswith(prefix)
        and str(r.get("created_at") or "") <= removed_at
        and r.get("status") == "completed"
        and r.get("conclusion") in _EJECTING
    ]
    if not failed:
        return []
    branch = max(failed, key=lambda r: str(r.get("created_at")))["head_branch"]
    return [r for r in failed if r["head_branch"] == branch]


def group_ahead(
    runs: Sequence[dict[str, Any]], repo: str, branch: str
) -> tuple[str, ...]:
    """The pull requests ahead of ``branch`` in its group, nearest first, keyed ``repo#n``."""
    by_head = {
        str(r.get("head_sha")): str(r.get("head_branch") or "")
        for r in runs
        if str(r.get("head_branch") or "").startswith(_BRANCH_PREFIX)
    }
    ahead: list[str] = []
    seen: set[str] = set()
    sha = branch.rpartition("-")[2]
    while sha in by_head and sha not in seen:
        seen.add(sha)
        branch = by_head[sha]
        number = re.search(r"/pr-(\d+)-[0-9a-f]+$", branch)
        if number is None:
            break
        ahead.append(f"{repo}#{number[1]}")
        sha = branch.rpartition("-")[2]
    return tuple(ahead)


def _is_drop(live: dict[str, Any] | None) -> bool:
    return bool(
        live
        and live.get("queue_rejected")
        and live.get("queue_ejected_at")
        and str(live.get("state") or "OPEN").upper() == "OPEN"
    )


class HandlerLandingQueueDropRead:
    """EFFECT: fill ``queue_failed_test`` and ``queue_group_ahead`` of each dropped head."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelLandingQueueDropReadRequest
    ) -> ModelLandingQueueDropReadResult:
        live = dict(request.live)
        unread: dict[str, str] = {}
        runs_of: dict[str, list[dict[str, Any]]] = {}
        filled = 0
        read_failure: str | None = None
        for key, read in request.live.items():
            base = request.bases.get(key)
            if read is None or not base or not _is_drop(read):
                continue
            repo, _, number = key.partition("#")
            try:
                github: ProtocolQueueDropGithub = self._container.get_service(
                    GITHUB_PROTOCOL
                )
                transport = github.for_repository(f"{OWNER}/{repo}")
                if repo not in runs_of:
                    runs_of[repo] = self._runs(transport, repo, github.limits)
                group = ejecting_group(
                    runs_of[repo], base, number, str(read["queue_ejected_at"])
                )
                if not group:
                    raise _UnreadError("no failed merge group found for the drop")
                live[key] = {
                    **read,
                    "queue_failed_test": self._first_failed(
                        transport, repo, group, github.limits
                    ),
                    "queue_group_ahead": group_ahead(
                        runs_of[repo], repo, str(group[0]["head_branch"])
                    ),
                }
                filled += 1
            except (_UnreadError, GithubLandingTransportError) as exc:
                unread[key] = str(exc)
                if isinstance(exc, _ReadFailedError | GithubLandingTransportError):
                    read_failure = read_failure or str(exc)
        return ModelLandingQueueDropReadResult(
            correlation_id=request.correlation_id,
            live=live,
            unread=unread,
            terminal_failure_cause=None if filled else read_failure,
        )

    @staticmethod
    def _get(
        transport: ProtocolQueueDropTransport,
        request: ModelGithubHttpRequest,
        what: str,
        field: str,
    ) -> list[dict[str, Any]]:
        response = transport.send_sync(request)
        rows = (response.body or {}).get(field)
        if response.status != 200 or not isinstance(rows, list):
            raise _ReadFailedError(f"{what} read answered {response.status}")
        return [r for r in rows if isinstance(r, dict)]

    def _runs(
        self,
        transport: ProtocolQueueDropTransport,
        repo: str,
        limits: ModelQueueDropReadLimits,
    ) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for page in range(1, limits.max_pages + 1):
            first = workflow_runs_request(
                f"{OWNER}/{repo}", per_page=LIST_PAGE_SIZE, event="merge_group"
            )
            # The shared builder takes no page; its path always carries a query.
            request = first.model_copy(update={"path": f"{first.path}&page={page}"})
            rows = self._get(transport, request, "run list", "workflow_runs")
            runs += rows
            if len(rows) < LIST_PAGE_SIZE:
                break
        return runs

    def _jobs(
        self,
        transport: ProtocolQueueDropTransport,
        slug: str,
        run_id: int,
        limits: ModelQueueDropReadLimits,
    ) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for page in range(1, limits.max_pages + 1):
            request = run_jobs_request(slug, run_id, page=page)
            rows = self._get(transport, request, "run jobs", "jobs")
            jobs += rows
            if len(rows) < LIST_PAGE_SIZE:
                break
        return jobs

    def _first_failed(
        self,
        transport: ProtocolQueueDropTransport,
        repo: str,
        group: Sequence[dict[str, Any]],
        limits: ModelQueueDropReadLimits,
    ) -> str:
        slug = f"{OWNER}/{repo}"
        jobs = [
            job
            for run in group
            for job in self._jobs(transport, slug, int(run["id"]), limits)
            if job.get("conclusion") in _FAILED_JOB
            and str(job.get("name") or "").lower() != _SUMMARY_JOB
        ]
        found: list[tuple[str, str]] = []
        for job in jobs[: limits.max_job_logs]:
            response = transport.send_bytes_sync(
                job_log_request(slug, int(job["id"])),
                limit=_LOG_TAIL_BYTES,
                keep="tail",
            )
            if response.status != 200:
                raise _ReadFailedError(f"job log read answered {response.status}")
            line = first_failed_line(response.content.decode("utf-8", "replace"))
            if line:
                found.append(line)
        if not found:
            raise _UnreadError("no failed test line in the group's failed jobs")
        return min(found)[1]
