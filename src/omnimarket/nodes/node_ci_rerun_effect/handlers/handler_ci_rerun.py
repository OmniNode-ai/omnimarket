# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_ci_rerun_effect [OMN-8962].

EFFECT node. Serial-in-handler execution per Phase 1 audit.
Triggers GitHub's rerun-failed-jobs API for the PR's most recent failed workflow
run. Only reruns failed jobs; does not retrigger successful ones.

The GitHub token is resolved at handle() time from the contract-declared
``api_key_ref`` (``GITHUB_TOKEN``) — no direct ``os.environ`` read.

OMN-19831: every REST call goes through the shared landing transport
(``omnimarket.github_landing``), the same request builders and send path
node_pr_landing_github_effect uses.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from pydantic import SecretStr

from omnimarket.github_landing.github_landing_requests import (
    GithubLandingRequestError,
    create_commit_request,
    fast_forward_ref_request,
    git_commit_request,
    git_ref_request,
    rerun_failed_jobs_request,
    run_jobs_request,
    split_repository,
    workflow_run_request,
)
from omnimarket.github_landing.github_landing_transport import (
    GithubLandingTransportError,
    UrllibGithubLandingTransport,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)
from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.nodes.contract_topics import contract_secret_ref
from omnimarket.nodes.node_ci_rerun_effect.models.model_ci_rerun_triggered_event import (
    ModelCiRerunTriggeredEvent,
)
from omnimarket.nodes.node_merge_sweep_triage_orchestrator.models.model_triage_request import (
    ModelCiRerunCommand,
)

_log = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"


def _rerun_run_request(repository: str, run_id: int) -> ModelGithubHttpRequest:
    """POST re-run of a whole workflow run, every job, as a new attempt."""
    owner, name = split_repository(repository)
    return ModelGithubHttpRequest(
        method="POST", path=f"/repos/{owner}/{name}/actions/runs/{run_id}/rerun"
    )


class HandlerCiRerunEffect:
    """EFFECT: trigger the GitHub rerun-failed-jobs API on a PR's failing run.

    Canonical thin shape (OMN-14242): ``handle()`` takes a single typed
    ``ModelCiRerunCommand`` payload and returns the typed
    ``ModelCiRerunTriggeredEvent`` result directly — no envelope, no
    ``ModelHandlerOutput`` wrapper, no coercion; the runtime wraps.
    """

    async def handle(self, request: ModelCiRerunCommand) -> ModelCiRerunTriggeredEvent:
        """Trigger CI rerun. Real work runs inline before returning.

        The GitHub token ref-name is sourced from the contract ``secrets`` block
        (OMN-12856) and resolved at the effect boundary via the canonical
        secret-store resolver — never read from env directly in this handler.
        """
        _github_ref = contract_secret_ref(_CONTRACT_PATH, "GITHUB_TOKEN")
        github_secret = await resolve_api_key_async(_github_ref)
        if github_secret is None:
            raise RuntimeError(
                f"api_key_ref {_github_ref!r} resolved to None — "
                "ensure GITHUB_TOKEN is set in the secret store."
            )
        token = github_secret.get_secret_value()

        t0 = time.monotonic()
        triggered: bool
        error: str | None
        if request.retrigger_mode == "empty_commit":
            # OMN-13416 — a required workflow produced 0 runs on HEAD (GitHub
            # dropped the dispatch event). There is no run to rerun; push an
            # empty commit on the head branch to re-fire the dropped events.
            if not request.head_branch:
                triggered, error = False, "empty_commit requires head_branch"
            elif not request.head_sha:
                triggered, error = False, "empty_commit requires head_sha"
            else:
                triggered, error = await self._empty_commit(
                    request.repo,
                    request.head_branch,
                    request.head_sha,
                    request.pr_number,
                    token,
                )
        elif request.retrigger_mode == "rerun_run":
            if not request.run_id_github:
                triggered, error = False, "rerun_run requires run_id_github"
            else:
                triggered, error = await asyncio.to_thread(
                    self._rerun_run_sync, request.run_id_github, request.repo, token
                )
        else:
            if not request.run_id_github:
                triggered, error = False, "rerun_failed requires run_id_github"
            else:
                triggered, error = await self._rerun(
                    request.run_id_github, request.repo, token
                )
        elapsed = time.monotonic() - t0

        if triggered:
            _log.info(
                "CI re-trigger (%s): %s#%s run=%s branch=%s (elapsed=%.2fs)",
                request.retrigger_mode,
                request.repo,
                request.pr_number,
                request.run_id_github,
                request.head_branch,
                elapsed,
            )
        else:
            _log.error(
                "CI re-trigger (%s) FAILED: %s#%s run=%s branch=%s error=%r "
                "(elapsed=%.2fs)",
                request.retrigger_mode,
                request.repo,
                request.pr_number,
                request.run_id_github,
                request.head_branch,
                error,
                elapsed,
            )

        return ModelCiRerunTriggeredEvent(
            pr_number=request.pr_number,
            repo=request.repo,
            correlation_id=request.correlation_id,
            run_id=request.run_id,
            total_prs=request.total_prs,
            run_id_github=request.run_id_github,
            rerun_triggered=triggered,
            error=error,
            elapsed_seconds=elapsed,
        )

    async def _rerun(
        self, run_id_github: str, repo: str, token: str
    ) -> tuple[bool, str | None]:
        """Trigger GitHub's rerun-failed-jobs workflow-run API."""
        return await asyncio.to_thread(self._rerun_sync, run_id_github, repo, token)

    def _rerun_sync(
        self, run_id_github: str, repo: str, token: str
    ) -> tuple[bool, str | None]:
        try:
            split_repository(repo)
        except GithubLandingRequestError:
            return False, f"invalid repo slug: {repo!r}"
        if not run_id_github.isdigit() or int(run_id_github) <= 0:
            return False, f"invalid run id: {run_id_github!r}"
        transport = UrllibGithubLandingTransport(SecretStr(token))
        try:
            run = self._api_json(
                transport, workflow_run_request(repo, int(run_id_github))
            )
            refusal = self._superseded_refusal(transport, repo, run)
            if refusal is not None:
                return False, refusal
            response = transport.send_sync(
                rerun_failed_jobs_request(repo, int(run_id_github))
            )
        except _GithubCallError as exc:
            return False, str(exc)
        except GithubLandingTransportError as exc:
            return False, str(exc)
        if 200 <= response.status < 300:
            return True, None
        return False, response.message()

    def _rerun_run_sync(
        self, run_id_github: str, repo: str, token: str
    ) -> tuple[bool, str | None]:
        """Re-run a whole run, only when it failed or holds a ghost job (OMN-27739).

        A ghost is a run that is completed while one of its jobs still reads
        in_progress: the check never resolves and no failed job exists for
        rerun-failed-jobs. A run still in progress, or one that finished clean,
        is refused before any write.
        """
        try:
            split_repository(repo)
        except GithubLandingRequestError:
            return False, f"invalid repo slug: {repo!r}"
        if not run_id_github.isdigit() or int(run_id_github) <= 0:
            return False, f"invalid run id: {run_id_github!r}"
        run_id = int(run_id_github)
        transport = UrllibGithubLandingTransport(SecretStr(token))
        try:
            run = self._api_json(transport, workflow_run_request(repo, run_id))
            jobs_body = self._api_json(transport, run_jobs_request(repo, run_id))
            refusal = whole_run_rerun_refusal(run, jobs_body.get("jobs"))
            if refusal is not None:
                return False, refusal
            refusal = self._superseded_refusal(transport, repo, run)
            if refusal is not None:
                return False, refusal
            response = transport.send_sync(_rerun_run_request(repo, run_id))
        except _GithubCallError as exc:
            return False, str(exc)
        except GithubLandingTransportError as exc:
            return False, str(exc)
        if 200 <= response.status < 300:
            return True, None
        return False, response.message()

    async def _empty_commit(
        self,
        repo: str,
        head_branch: str,
        expected_head_sha: str,
        pr_number: int,
        token: str,
    ) -> tuple[bool, str | None]:
        """Push an empty commit on ``head_branch`` to re-trigger CI (OMN-13416)."""
        return await asyncio.to_thread(
            self._empty_commit_sync,
            repo,
            head_branch,
            expected_head_sha,
            pr_number,
            token,
        )

    def _empty_commit_sync(
        self,
        repo: str,
        head_branch: str,
        expected_head_sha: str,
        pr_number: int,
        token: str,
    ) -> tuple[bool, str | None]:
        """Create an empty commit on the head branch via the Git Data API.

        Reuses HEAD's tree (zero file change) with HEAD as the single parent,
        then fast-forwards the branch ref. This re-fires the workflow-dispatch
        events that GitHub dropped without altering any content.
        """
        try:
            split_repository(repo)
        except GithubLandingRequestError:
            return False, f"invalid repo slug: {repo!r}"
        if not head_branch:
            return False, "empty head_branch for empty_commit re-trigger"
        if not expected_head_sha:
            return False, "empty expected_head_sha for empty_commit re-trigger"

        transport = UrllibGithubLandingTransport(SecretStr(token))
        try:
            # 1. Resolve the branch's current commit SHA.
            ref = self._api_json(transport, git_ref_request(repo, head_branch))
            ref_object = ref.get("object")
            head_sha = ref_object.get("sha") if isinstance(ref_object, dict) else None
            if not head_sha:
                return False, f"could not resolve head SHA for {head_branch}"
            if head_sha != expected_head_sha:
                return (
                    False,
                    f"head branch moved: expected {expected_head_sha}, got {head_sha}",
                )

            # 2. Read the head commit to reuse its tree (empty diff).
            head_commit = self._api_json(transport, git_commit_request(repo, head_sha))
            commit_tree = head_commit.get("tree")
            tree_sha = commit_tree.get("sha") if isinstance(commit_tree, dict) else None
            if not tree_sha:
                return False, f"could not resolve tree SHA for {head_sha}"

            # 3. Create a new commit pointing at the same tree, parent=HEAD.
            new_commit = self._api_json(
                transport,
                create_commit_request(
                    repo,
                    message=(
                        f"ci: re-trigger dropped required workflows on "
                        f"#{pr_number} (OMN-13416)"
                    ),
                    tree_sha=tree_sha,
                    parent_sha=head_sha,
                ),
            )
            new_sha = new_commit.get("sha")
            if not isinstance(new_sha, str) or not new_sha:
                return False, "commit creation returned no sha"

            # 4. Fast-forward the branch ref to the new commit.
            self._api_json(
                transport, fast_forward_ref_request(repo, head_branch, new_sha)
            )
            return True, None
        except _GithubCallError as exc:
            return False, str(exc)
        except GithubLandingTransportError as exc:
            return False, str(exc)

    def _api_json(
        self,
        transport: UrllibGithubLandingTransport,
        request: ModelGithubHttpRequest,
    ) -> dict[str, object]:
        """Send one GitHub REST call and return its JSON body, or raise."""
        response = transport.send_sync(request)
        if not 200 <= response.status < 300:
            raise _GithubCallError(response.message())
        return dict(response.body or {})

    def _superseded_refusal(
        self,
        transport: UrllibGithubLandingTransport,
        repo: str,
        run: dict[str, object],
    ) -> str | None:
        """Refuse a re-run whose run is not on the branch's live head.

        The live head is read at call time and never cached: re-reading it at
        the top of a loop and re-running minutes later is the shape that failed
        on 2026-11-12.
        """
        branch = run.get("head_branch")
        if not isinstance(branch, str) or not branch:
            return (
                "the run names no head branch, so its head cannot be compared "
                "with the live one; the re-run is refused"
            )
        ref = self._api_json(transport, git_ref_request(repo, branch))
        ref_object = ref.get("object")
        live_head = ref_object.get("sha") if isinstance(ref_object, dict) else None
        return superseded_head_refusal(run, live_head)


_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
_UNFINISHED_JOB_STATUSES = frozenset({"in_progress", "queued", "waiting", "pending"})


def whole_run_rerun_refusal(run: dict[str, object], jobs: object) -> str | None:
    """Why a whole-run re-run is refused, or None when it is allowed (OMN-27739).

    Allowed only for a completed run that failed, or that is completed while a
    job of its current attempt still reads unfinished (a ghost). Only the first
    page of the run's jobs is read.
    """
    if run.get("status") != "completed":
        return f"run is not completed (status={run.get('status')!r}); not re-run"
    if run.get("conclusion") in _FAILED_CONCLUSIONS:
        return None
    job_rows = (
        [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []
    )
    # The first page of filter=all can contain only earlier attempts.
    # Never promote its highest job attempt to the current run attempt.
    current = run.get("run_attempt")
    if "run_attempt" in run or any("run_attempt" in job for job in job_rows):
        if type(current) is not int or current < 1:
            return "cannot identify the current run attempt; not re-run"
        if any(
            type(n := job.get("run_attempt")) is int and n > current for job in job_rows
        ):
            return "jobs are newer than the run observation; not re-run"
        job_rows = [
            job
            for job in job_rows
            if type(job.get("run_attempt")) is int and job["run_attempt"] == current
        ]
    if any(job.get("status") in _UNFINISHED_JOB_STATUSES for job in job_rows):
        return None
    return (
        "run is completed and neither failed nor holds a ghost job "
        "(no job reads unfinished); not re-run"
    )


def superseded_head_refusal(run: dict[str, object], live_head: object) -> str | None:
    """Why a re-run is refused for being on a superseded head (OMN-28986).

    Every workflow in this organisation carries a concurrency group keyed by
    the ref, so a re-run started on an OLDER head evicts the run on the live
    head: the pull request reads cancelled across its checks and the next run
    is blocked. Measured on omnimarket#9964 on 2027-01-01, where four re-runs
    on ``ab5b7ca3`` cancelled the runs on ``69f71f4e`` and cost the author
    about fifteen minutes, and again on 2026-11-12 in another repository,
    where the same eviction produced 23 cancelled checks that read like a
    broken branch and were nothing of the kind.

    Fails closed: a head that cannot be read as a head is refused rather than
    assumed current, because an unverified head is the case that cancels the
    live run. GitHub answers a deleted branch with an error body, so a value
    that is not exactly 40 hexadecimal characters is not a head.
    """
    run_head = run.get("head_sha")
    if not _is_sha(run_head):
        return (
            f"the run's head_sha read back as {run_head!r}, which is not a "
            "commit; a re-run is not confirmed current, so it is refused"
        )
    if not _is_sha(live_head):
        return (
            f"the live head read back as {live_head!r}, which is not a commit; "
            "a re-run is not confirmed current, so it is refused"
        )
    if run_head != live_head:
        return (
            f"the run is on head {run_head}, superseded by {live_head}; a "
            "re-run would start later than the live run and evict it, so it "
            "is refused. Re-run the live head's own run instead"
        )
    return None


def _is_sha(value: object) -> bool:
    """A commit is exactly 40 hexadecimal characters and nothing else."""
    return (
        isinstance(value, str)
        and len(value) == 40
        and all(c in "0123456789abcdef" for c in value)
    )


class _GithubCallError(RuntimeError):
    """A GitHub call answered with a non-2xx status; the message is GitHub's."""
