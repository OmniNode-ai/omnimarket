# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Effect handler for node_github_repo_gateway_effect.

Resolves the GitHub token at the effect boundary, builds the real read
transport, and dispatches the requested read operation. Read-only: it performs
network reads and emits the typed result as its terminal event — no mutation of
GitHub state.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, BinaryIO, Literal, cast
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.config.state_root import resolve_onex_state_root
from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    next_page_request,
    pull_request_request,
    split_repository,
)
from omnimarket.github_landing.github_landing_transport import (
    MAX_LOG_READ_BYTES,
    JobLogWindow,
    _read_capped,
    _read_window,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.github_usage_log import call_attribution
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.models.github_landing.model_transport_error import (
    GitHubNotFoundError,
    GitHubRateLimitedError,
    GitHubTransportError,
    refusal_error,
)
from omnimarket.models.model_github_gateway_io import (
    DEFAULT_LOG_TAIL_BYTES,
    EnumGithubGatewayOperation,
    EnumPrCommitListUnknown,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelGithubGatewayResponse,
    ModelJobLogFillResult,
    ModelJobLogTailResult,
    ModelMergedPrResult,
    ModelNotFoundResult,
    ModelPrCommit,
    ModelPrCommitList,
    ModelRateLimitedResult,
)
from omnimarket.models.model_job_log_cache_miss import (
    JOB_LOG_BUSY,
    JOB_LOG_CACHE_MISS,
    JOB_LOG_FILL_TIMEOUT,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import (
    dispatch_typed,
    not_found_result,
    rate_limited_result,
)
from omnimarket.nodes.node_github_repo_gateway_effect.handlers.miss_fill_budget import (
    MissFillBudget,
    MissFillBudgetSpentError,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_job_log_cache import (
    ModelCachedJobLog,
    ModelJobLogCachePolicy,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_pr_commit_list_policy import (
    ModelPrCommitListPolicy,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    _MAX_PAGES,
    _checked,
    _nested_raw,
    _nested_str,
    _require,
    read_job_log_fill,
    read_job_log_tail,
)
from omnimarket.nodes.node_github_repo_gateway_effect.token_resolver import (
    resolve_read_credential_async,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
    RealGitHubReadTransport,
)

_HANDLER_ID = "node_github_repo_gateway_effect"
_LOCK_POLL_SECONDS = 0.05
_COMMIT_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
_JOB_LOG_OPERATIONS = frozenset(
    {EnumGithubGatewayOperation.JOB_LOG_TAIL, EnumGithubGatewayOperation.JOB_LOG_FILL}
)


def declared_cache_policy() -> ModelJobLogCachePolicy:
    """The policy from the settings store, else an overlay file, else the contract.

    No root is resolved. The store is read on every call, so a changed record is in
    force without a restart. A declared store that does not answer refuses, and so
    does an overlay file that was there and is gone by the time it is read.
    """
    overlay_id = "github_job_logs"
    had_file = find_node_overlay(overlay_id) is not None
    try:
        return load_structured_overlay(overlay_id, ModelJobLogCachePolicy)
    except NodeOverlayNotFoundError:
        if had_file:
            raise
    return ModelJobLogCachePolicy.model_validate(_contract_block("job_log_cache"))


def _contract_block(name: str) -> object:
    """One top-level block of this node's contract.yaml."""
    import yaml

    contract = Path(__file__).parents[1] / "contract.yaml"
    return yaml.safe_load(contract.read_text())[name]


def lane_reads_cache_only() -> bool:
    """Whether a lane's ``job-log`` read answers from the cache only (declared, never coded)."""
    return declared_cache_policy().lane_reads_cache_only


def lane_job_log_flag() -> str | None:
    """The request flag a lane's ``job-log`` read carries, from the declared policy."""
    policy = declared_cache_policy()
    if not policy.lane_reads_cache_only:
        return None
    return "fill_on_miss" if policy.lane_miss_fill_max > 0 else "cache_only"


def cache_policy() -> ModelJobLogCachePolicy:
    """Use the existing host read-cache root, with an optional typed overlay."""
    policy = declared_cache_policy()
    root = policy.root or (
        resolve_onex_state_root(purpose="GitHub job-log cache")
        / "github-read-cache"
        / "job-logs"
    )
    return policy.model_copy(update={"root": root})


def declared_commit_list_policy() -> ModelPrCommitListPolicy:
    """The commit list's bounds, as contract.yaml declares them."""
    return ModelPrCommitListPolicy.model_validate(_contract_block("pr_commit_list"))


# --- the merged_pr read (OMN-21146) and its commit list (OMN-28603) -------------


def merged_pr_read(
    transport: GitHubReadTransportProtocol, request: ModelGithubGatewayRequest
) -> ModelMergedPrResult:
    """PR state and merge details; with ``include_commits``, its original commits."""
    pr_number = _require(request.pr_number, "pr_number")
    pr = _pull_request_body(transport, request.repo, pr_number)
    result = _merged_pr_result(transport, request.repo, pr_number, pr)
    if not request.include_commits:
        return result
    commit_list = _read_pr_commit_list(transport, request.repo, pr, result)
    return result.model_copy(update={"commit_list": commit_list})


def _commits_request(repo: str, pr_number: int) -> ModelGithubHttpRequest:
    """GET the first page of a pull request's commits, oldest first."""
    owner, name = split_repository(repo)
    return ModelGithubHttpRequest(
        method="GET",
        path=f"/repos/{owner}/{name}/pulls/{pr_number}/commits?per_page={LIST_PAGE_SIZE}",
    )


def _pull_request_body(
    transport: GitHubReadTransportProtocol, repo: str, pr_number: int
) -> dict[str, object]:
    pr_request = pull_request_request(repo, pr_number)
    return _checked(pr_request, transport.send_sync(pr_request))


def _merged_pr_result(
    transport: GitHubReadTransportProtocol,
    repo: str,
    pr_number: int,
    pr: dict[str, object],
) -> ModelMergedPrResult:
    merged = bool(pr.get("merged", False))
    merge_sha = pr.get("merge_commit_sha")
    if merged and not isinstance(merge_sha, str):
        # OMN-19528: REST leaves the key out of a merged PR on the deployed
        # lane; GraphQL still names the merge commit.
        merge_sha = transport.fetch_pr_detail(repo, pr_number).get("mergeCommitOid")
    merged_at = pr.get("merged_at")
    return ModelMergedPrResult(
        repo=repo,
        pr_number=pr_number,
        state="MERGED" if merged else str(pr.get("state", "")).upper(),
        merged=merged,
        head_sha=_nested_str(pr.get("head"), "sha"),
        head_ref=_nested_str(pr.get("head"), "ref"),
        base_ref=_nested_str(pr.get("base"), "ref"),
        # GitHub also supplies a test merge SHA for an unmerged PR.
        merge_commit_sha=merge_sha if merged and isinstance(merge_sha, str) else None,
        merged_at=merged_at if isinstance(merged_at, str) else None,
    )


def _pr_identity(
    pr: dict[str, object], result: ModelMergedPrResult
) -> tuple[object, ...]:
    """What must not move while the commit pages are read."""
    return (
        _nested_raw(_nested_raw(pr.get("base"), "repo"), "full_name"),
        pr.get("number"),
        result.merged,
        result.head_sha,
        result.merge_commit_sha,
        pr.get("commits"),
    )


def _unknown_commit_list(
    reason: EnumPrCommitListUnknown,
    *,
    expected: int | None = None,
    read: int = 0,
) -> ModelPrCommitList:
    return ModelPrCommitList(
        complete=False, unknown_reason=reason, expected_count=expected, read_count=read
    )


def _read_pr_commit_list(
    transport: GitHubReadTransportProtocol,
    repo: str,
    pr: dict[str, object],
    result: ModelMergedPrResult,
) -> ModelPrCommitList:
    """The PR's original commits, complete only when nothing can be missing."""
    if not result.merged:
        return _unknown_commit_list(EnumPrCommitListUnknown.NOT_MERGED)
    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        return _unknown_commit_list(EnumPrCommitListUnknown.MISSING_COUNT)
    policy = declared_commit_list_policy()
    if expected >= policy.list_cap:
        return _unknown_commit_list(
            EnumPrCommitListUnknown.LIST_AT_CAP, expected=expected
        )

    items: list[object] = []
    page: ModelGithubHttpRequest | None = _commits_request(repo, result.pr_number)
    for _page in range(_MAX_PAGES):
        if page is None:
            break
        try:
            response = transport.send_sync(page)
            body = _checked(page, response)
        except GitHubRateLimitedError:
            raise
        except GitHubTransportError:
            return _unknown_commit_list(
                EnumPrCommitListUnknown.PAGE_UNREAD,
                expected=expected,
                read=len(items),
            )
        values = body.get("value")
        items.extend(values if isinstance(values, list) else [])
        page = next_page_request(response)

    def unknown(reason: EnumPrCommitListUnknown) -> ModelPrCommitList:
        return _unknown_commit_list(reason, expected=expected, read=len(items))

    after_pr = _pull_request_body(transport, repo, result.pr_number)
    after = _merged_pr_result(transport, repo, result.pr_number, after_pr)
    before_identity = _pr_identity(pr, result)
    if (
        before_identity != _pr_identity(after_pr, after)
        or None in before_identity
        or pr.get("number") != result.pr_number
    ):
        return unknown(EnumPrCommitListUnknown.CHANGED_WHILE_READING)

    commits: list[ModelPrCommit] = []
    for item in items:
        sha = _nested_raw(item, "sha")
        if not isinstance(sha, str) or not _COMMIT_SHA_PATTERN.fullmatch(sha):
            return unknown(EnumPrCommitListUnknown.MISSING_COMMIT_ID)
        message = _nested_raw(_nested_raw(item, "commit"), "message")
        if not isinstance(message, str) or not message.strip():
            return unknown(EnumPrCommitListUnknown.MISSING_MESSAGE)
        commits.append(ModelPrCommit(sha=sha, message=message))
    if len({commit.sha for commit in commits}) != len(commits):
        return unknown(EnumPrCommitListUnknown.DUPLICATE_COMMIT)
    if len(commits) != expected:
        return unknown(EnumPrCommitListUnknown.COUNT_MISMATCH)
    if commits[-1].sha != result.head_sha:
        return unknown(EnumPrCommitListUnknown.HEAD_NOT_LAST)
    if sum(len(c.message.encode()) for c in commits) > policy.max_message_bytes:
        return unknown(EnumPrCommitListUnknown.MESSAGES_TOO_LARGE)
    return ModelPrCommitList(
        complete=True,
        expected_count=expected,
        read_count=len(commits),
        commits=commits,
    )


class _SpoolWindow(JobLogWindow):
    """The existing streaming transport feeds a private file instead of a RAM buffer."""

    def __init__(
        self,
        stream: BinaryIO,
        *,
        expires_at: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(start=0, length=MAX_LOG_READ_BYTES)
        self.stream = stream
        self.digest = hashlib.sha256()
        self.expires_at = expires_at
        self.clock = clock

    def feed(self, chunk: bytes) -> None:
        if self.expires_at is not None and self.clock() > self.expires_at:
            raise GitHubTransportError(
                f"{JOB_LOG_FILL_TIMEOUT}: the log download outlasted its declared "
                f"deadline; nothing was cached for this job and a retry starts over"
            )
        self.stream.write(chunk)
        self.digest.update(chunk)

    def close(self, *, complete: bool) -> None:
        self.stream.flush()


class JobLogCacheTransport:
    """Job-scoped transport inside the existing gateway handler and event contract."""

    def __init__(
        self,
        root: Path,
        transport: GitHubReadTransportProtocol | None,
        *,
        ttl_seconds: int = 86400,
        miss_budget: MissFillBudget | None = None,
        lock_wait_seconds: float = 30.0,
        download_deadline_seconds: float = 45.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root, self.transport, self.ttl_seconds = root, transport, ttl_seconds
        self.miss_budget = miss_budget
        self.lock_wait_seconds = lock_wait_seconds
        self.download_deadline_seconds = download_deadline_seconds
        self.clock = clock
        self._miss_spent = False

    def handle(
        self, request: ModelGithubGatewayRequest
    ) -> (
        ModelJobLogTailResult
        | ModelJobLogFillResult
        | ModelNotFoundResult
        | ModelRateLimitedResult
    ):
        try:
            return self._handle(request)
        except GitHubNotFoundError as exc:
            return not_found_result(request, exc)
        except GitHubRateLimitedError as exc:
            return rate_limited_result(request, exc)

    def _handle(
        self, request: ModelGithubGatewayRequest
    ) -> ModelJobLogTailResult | ModelJobLogFillResult:
        if request.job_id is None:
            raise ValueError("job log requires job_id")
        self.request = request
        self._miss_spent = False
        # A fill wants the whole log in the shared cache, so it never settles for a runner's
        # partial copy of the window.
        legacy = (
            None
            if request.operation is EnumGithubGatewayOperation.JOB_LOG_FILL
            else self._legacy_view(request)
        )
        if legacy is not None:
            return legacy
        key = hashlib.sha256(
            f"{request.repo.lower()}:{request.job_id}".encode()
        ).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.raw = self.root / f"{key}.log"
        self.meta = self.root / f"{key}.meta.json"
        self.job = self.root / f"{key}.job.json"
        with (self.root / f"{key}.lock").open("a") as lock:
            self._take_lock(lock)
            # The read function applies the same tail, offset and timestamp step
            # semantics to local bytes as it does to a live transport.
            read = (
                read_job_log_fill
                if request.operation is EnumGithubGatewayOperation.JOB_LOG_FILL
                else read_job_log_tail
            )
            return read(cast(GitHubReadTransportProtocol, self), request)

    def _take_lock(self, lock: IO[str]) -> None:
        """Take the per-job lock, or refuse JOB-LOG-BUSY once the declared wait is spent.

        A blocking lock left a request with no terminal reply for as long as another
        request or the filler held the job's lock.
        """
        expires_at = self.clock() + self.lock_wait_seconds
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if self.clock() >= expires_at:
                    raise GitHubTransportError(
                        f"{JOB_LOG_BUSY}: job {self.request.job_id} of "
                        f"{self.request.repo} is being read or filled by another request "
                        f"and its lock was not free within {self.lock_wait_seconds:g} s; "
                        f"retry the read"
                    ) from None
                time.sleep(_LOCK_POLL_SECONDS)

    def _legacy_view(
        self, request: ModelGithubGatewayRequest
    ) -> ModelJobLogTailResult | None:
        """Reuse a covered window from the runner's existing successful-read cache.

        A partial cached tail is never represented as a complete log. Unsupported
        steps and uncovered bytes remain misses. Replacement characters make byte
        coordinates ambiguous, so those fragments cannot supply a new window.
        """
        if request.step is not None:
            return None
        for path in self.root.parent.glob("*.json"):
            try:
                if not 0 <= time.time() - path.stat().st_mtime < self.ttl_seconds:
                    continue
                envelope = json.loads(json.loads(path.read_text())["stdout"])
                if (
                    envelope.get("outcome") != "completed"
                    or envelope.get("verb") != "job-log"
                ):
                    continue
                saved = ModelJobLogTailResult.model_validate(envelope["result"])
                if (saved.repo.lower(), saved.job_id) != (
                    request.repo.lower(),
                    request.job_id,
                ):
                    continue
                if saved.read_ceiling_hit or "\ufffd" in saved.text:
                    continue
                data = saved.text.encode()
                start = request.offset_bytes
                length = request.length_bytes or DEFAULT_LOG_TAIL_BYTES
                if start is None:
                    length = request.tail_bytes
                    start = max(0, saved.total_bytes - length)
                start = min(start, saved.total_bytes)
                end = min(start + length, saved.total_bytes)
                if (
                    not saved.start_offset
                    <= start
                    <= end
                    <= saved.start_offset + len(data)
                ):
                    continue
                text = data[
                    start - saved.start_offset : end - saved.start_offset
                ].decode()
                return ModelJobLogTailResult(
                    repo=request.repo,
                    job_id=saved.job_id,
                    total_bytes=saved.total_bytes,
                    text=text,
                    start_offset=start,
                    truncated=start > 0 or end < saved.total_bytes,
                    next_offset=end
                    if request.offset_bytes is not None and end < saved.total_bytes
                    else None,
                )
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return None

    def _network(self) -> GitHubReadTransportProtocol:
        if self.request.cache_only or self.transport is None:
            raise GitHubTransportError(
                f"{JOB_LOG_CACHE_MISS}: no GitHub call made; job {self.request.job_id} "
                f"of {self.request.repo} is not under the job-log cache path "
                f"{self.root} (entry {self.raw.name}); node_job_log_filler_effect "
                f"fills that cache from merge-relevant runs"
            )
        if (
            self.request.fill_on_miss
            and self.miss_budget is not None
            and not self._miss_spent
        ):
            try:
                self.miss_budget.spend(
                    repo=self.request.repo,
                    job_id=self.request.job_id,
                    correlation_id=str(self.request.correlation_id),
                )
            except MissFillBudgetSpentError:
                raise GitHubTransportError(
                    f"{JOB_LOG_CACHE_MISS}: no GitHub call made; the lane miss-fill "
                    f"budget ({self.miss_budget.max_fills} fills per "
                    f"{self.miss_budget.window_seconds} s) is spent; job "
                    f"{self.request.job_id} of {self.request.repo} is not under "
                    f"the job-log cache path {self.root} (entry {self.raw.name}); "
                    f"node_job_log_filler_effect fills that cache from merge-relevant runs"
                ) from None
            self._miss_spent = True
        return self.transport

    def _metadata(self) -> ModelCachedJobLog | None:
        try:
            age = time.time() - self.meta.stat().st_mtime
            if not 0 <= age < self.ttl_seconds:
                return None
            meta = ModelCachedJobLog.model_validate_json(self.meta.read_text())
            if (
                meta.repo.lower() != self.request.repo.lower()
                or meta.job_id != self.request.job_id
                or meta.total_bytes != self.raw.stat().st_size
                or meta.total_bytes > MAX_LOG_READ_BYTES
            ):
                return None
            with self.raw.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != meta.sha256:
                    return None
            return meta
        except (OSError, ValueError):
            return None

    def _log(self, request: ModelGithubHttpRequest) -> ModelCachedJobLog:
        meta = self._metadata()
        if meta is not None:
            return meta
        transport = self._network()
        fd, name = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                window = _SpoolWindow(
                    stream,
                    expires_at=self.clock() + self.download_deadline_seconds,
                    clock=self.clock,
                )
                response = transport.send_bytes_window_sync(request, window=window)
                if response.status != 200 or response.over_limit:
                    raise refusal_error(
                        response.status,
                        response.headers,
                        f"job log not cached: HTTP {response.status}, "
                        f"read_ceiling_hit={response.over_limit}",
                    )
                if stream.tell() != response.total_bytes:
                    raise GitHubTransportError("job log stream was incomplete")
                os.fsync(stream.fileno())
            meta = ModelCachedJobLog(
                repo=self.request.repo,
                job_id=cast(int, self.request.job_id),
                total_bytes=response.total_bytes,
                sha256=window.digest.hexdigest(),
                # Only quota readings survive; no redirect or authentication headers.
                headers={
                    k.lower(): v
                    for k, v in response.headers.items()
                    if k.lower().startswith("x-ratelimit-")
                },
            )
            temporary.replace(self.raw)
            self._store(self.meta, meta.model_dump_json())
            return meta
        finally:
            temporary.unlink(missing_ok=True)

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        # Step selection needs the job's completed step timestamps as well as bytes.
        if self._metadata() is not None and self.job.exists():
            return ModelGithubHttpResponse.model_validate_json(self.job.read_text())
        response = self._network().send_sync(request)
        if (
            response.status == 200
            and (response.body or {}).get("status") == "completed"
        ):
            self._store(self.job, response.model_dump_json())
        return response

    @staticmethod
    def _store(path: Path, text: str) -> None:
        fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(text)
            Path(name).replace(path)
        finally:
            Path(name).unlink(missing_ok=True)

    def send_bytes_sync(
        self,
        request: ModelGithubHttpRequest,
        *,
        limit: int,
        keep: Literal["head", "tail"],
    ) -> ModelGithubBytesResponse:
        meta = self._log(request)
        with self.raw.open("rb") as stream:
            content, total, over = _read_capped(stream, limit=limit, keep=keep)
        return ModelGithubBytesResponse(
            status=200,
            headers=meta.headers,
            content=content,
            total_bytes=total,
            over_limit=over,
            keep=keep,
        )

    def send_bytes_window_sync(
        self, request: ModelGithubHttpRequest, *, window: JobLogWindow
    ) -> ModelGithubBytesResponse:
        meta = self._log(request)
        with self.raw.open("rb") as stream:
            total, ceiling = _read_window(stream, window)
        return ModelGithubBytesResponse(
            status=200,
            headers=meta.headers,
            content=window.kept,
            total_bytes=total,
            over_limit=ceiling,
            keep="window",
        )


_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})


def _run_jobs(
    transport: GitHubReadTransportProtocol, request: ModelGithubGatewayRequest
) -> list[dict[str, Any]]:
    """The jobs of the workflow run a 404 job id names, empty when it is no run of this repo."""
    listing = transport.send_sync(
        ModelGithubHttpRequest(
            method="GET",
            path=(
                f"/repos/{request.repo}/actions/runs/{request.job_id}/jobs"
                "?filter=all&per_page=100&page=1"
            ),
        )
    )
    jobs = (listing.body or {}).get("jobs") if listing.status == 200 else None
    if not isinstance(jobs, list):
        return []
    return [job for job in jobs if isinstance(job, dict) and "id" in job]


def _sole_failed_job_id(jobs: list[dict[str, Any]]) -> int | None:
    """The id of the run's one failed job, None when none or several failed (OMN-27139)."""
    failed = [job for job in jobs if job.get("conclusion") in _FAILED_CONCLUSIONS]
    return int(failed[0]["id"]) if len(failed) == 1 else None


def _refuse_run_id(jobs: list[dict[str, Any]]) -> None:
    """Name the jobs when a 404 job id is really a workflow run id of this repo."""
    if jobs:
        ids = ", ".join(str(job["id"]) for job in jobs)
        raise GitHubTransportError(f"this is a run id; its jobs are: {ids}")


class HandlerGithubRepoGatewayEffect:
    """EFFECT: run one read operation against the GitHub API, typed result out."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    async def handle(
        self, request: ModelGithubGatewayRequest
    ) -> ModelHandlerOutput[None]:
        """Resolve the token, dispatch the read, emit the typed result event."""
        if (
            request.cache_only
            and request.operation is not EnumGithubGatewayOperation.JOB_LOG_TAIL
        ):
            raise ValueError("cache_only is supported only for job_log_tail")
        if (
            request.fill_on_miss
            and request.operation is not EnumGithubGatewayOperation.JOB_LOG_TAIL
        ):
            raise ValueError("fill_on_miss is supported only for job_log_tail")
        # A settings-store read blocks, so it runs off the event loop.
        policy = await asyncio.to_thread(cache_policy)
        assert policy.root is not None
        cache_only = request.cache_only
        if (
            request.fill_on_miss
            and request.operation is EnumGithubGatewayOperation.JOB_LOG_TAIL
            and policy.lane_miss_fill_max == 0
        ):
            cache_only = True
        # OMN-27927: the reader App's cached installation token, unless this
        # operation needs a permission the App lacks (contract github_identity).
        transport = (
            None
            if cache_only
            else RealGitHubReadTransport(
                (
                    await resolve_read_credential_async(
                        request.operation.value, request.repo
                    )
                ).token.get_secret_value()
            )
        )
        result: GithubGatewayResult
        # OMN-26906: every GitHub call inside the block writes one usage row naming this
        # operation and the request's correlation id (a to_thread worker inherits the context).
        with call_attribution(
            node="node_github_repo_gateway_effect",
            operation=request.operation.value,
            correlation_id=str(request.correlation_id),
        ):
            if request.operation in _JOB_LOG_OPERATIONS:
                # job_log_fill and an uncached job_log_tail share one path: a hit is served from
                # the host-shared cache, and a miss downloads that one job's log (the transport
                # above is None only for a cache_only tail, which refuses the miss instead).
                miss_budget = (
                    MissFillBudget(
                        policy.root,
                        max_fills=policy.lane_miss_fill_max,
                        window_seconds=policy.lane_miss_fill_window_seconds,
                    )
                    if request.fill_on_miss and policy.lane_miss_fill_max > 0
                    else None
                )
                cached_read = JobLogCacheTransport(
                    policy.root,
                    transport,
                    ttl_seconds=policy.ttl_seconds,
                    miss_budget=miss_budget,
                    lock_wait_seconds=policy.lock_wait_seconds,
                    download_deadline_seconds=policy.download_deadline_seconds,
                ).handle
                result = await asyncio.to_thread(cached_read, request)
                if (
                    isinstance(result, ModelNotFoundResult)
                    and result.http_status == 404
                    and transport is not None
                ):
                    jobs = await asyncio.to_thread(_run_jobs, transport, request)
                    failed_id = _sole_failed_job_id(jobs)
                    if failed_id is None:
                        _refuse_run_id(jobs)
                    else:
                        # A run id whose run has exactly one failed job reads that job.
                        result = await asyncio.to_thread(
                            cached_read,
                            request.model_copy(update={"job_id": failed_id}),
                        )
            else:
                assert transport is not None
                result = await asyncio.to_thread(dispatch_typed, request, transport)

        response = ModelGithubGatewayResponse(
            correlation_id=request.correlation_id,
            result=result,
        )
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id=_HANDLER_ID,
            events=(response,),
        )


__all__: list[str] = [
    "HandlerGithubRepoGatewayEffect",
    "lane_job_log_flag",
]
