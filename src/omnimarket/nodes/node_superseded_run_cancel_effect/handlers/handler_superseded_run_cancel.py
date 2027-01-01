# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_superseded_run_cancel_effect (OMN-17427).

One sweep request in, one result out. The handler reads the repository's
pending, queued and in-progress runs, then (after the run list, so every listed merge-group run
had its queue entry before the read) the merge queue of each base branch a
merge_group run builds for, decides with :func:`decide_superseded_runs` from
those two reads alone, and cancels what it selects. A run list that cannot be
read cancels nothing. A cancel GitHub refuses (the run finished first) is
reported in the result, not raised.

The same sweep frees a run that waits behind an older run of its change, and
starts again a cancelled run at a change's live head (OMN-28167). The live head
and the head's own runs are read just before the start; when either cannot be
read, that run is left as it is and the result says so.

Every GitHub call goes through the shared landing transport
(``omnimarket.github_landing``), the reads as the reader App and the cancels as
the person (OMN-28211): the contract's ``github_identity`` block decides.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    cancel_run_request,
    merge_queue_entries_request,
    pull_request_request,
    rerun_failed_jobs_request,
    workflow_runs_request,
)
from omnimarket.github_landing.github_landing_transport import (
    GithubLandingTransportError,
    UrllibGithubLandingTransport,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)
from omnimarket.handlers.github_app_installation_token import (
    GithubCredential,
    github_credential_async,
)
from omnimarket.nodes.contract_topics import contract_publish_topics
from omnimarket.nodes.node_superseded_run_cancel_effect.container.container_run_line import (
    RUN_LINE,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.handlers.decide_superseded_runs import (
    decide_superseded_runs,
    merge_group_bases,
    unjudged_merge_group_runs,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models import (
    ModelMergeQueueRead,
    ModelRunLineDecision,
    ModelRunLineRequest,
    ModelSupersededRunCancelledEvent,
    ModelSupersededRunRestart,
    ModelSupersededRunSkip,
    ModelSupersededRunSweepRequest,
    ModelSupersededRunSweepResult,
    ModelWorkflowRunFact,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.protocols import (
    ProtocolEventPublisher,
    ProtocolRunCancelTransport,
)

_log = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
# The operation names the contract's github_identity block judges.
_READ_OPERATION = "list_live_runs"
_CANCEL_OPERATION = "cancel_run"
# Read in this order: a run that moves pending -> queued -> in_progress between
# the reads shows up in a later one, so no live run slips them all. A run its
# concurrency group holds back is listed as pending and as nothing else.
_LIVE_STATUSES = ("pending", "queued", "in_progress")
_CANCELLED = "cancelled"
# A runaway pagination guard: 10 pages of 100 is far past any real run list.
_MAX_PAGES = 10
_CANCEL_ACCEPTED = 202
_RERUN_ACCEPTED = 201


class _RunListUnreadError(Exception):
    """Internal: the run list could not be read."""


class HandlerSupersededRunCancel:
    """EFFECT: cancel the runs a later push or a queue exit superseded, free a waiting run, restart a cancelled live one."""

    def __init__(
        self,
        transport: ProtocolRunCancelTransport | None = None,
        event_bus: ProtocolEventPublisher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._clock = clock
        self._transport = transport
        self._event_bus = event_bus
        topics = contract_publish_topics(_CONTRACT_PATH)
        self._cancelled_topic = next(t for t in topics if "-cancelled." in t)
        self._completed_topic = next(t for t in topics if "-sweep-completed." in t)

    async def handle(
        self, request: ModelSupersededRunSweepRequest
    ) -> ModelSupersededRunSweepResult:
        transport = self._transport
        reader_identity = ""
        if transport is None:
            reader = await self._credential(_READ_OPERATION, request.repo)
            reader_identity = f"{reader.identity.value}: {reader.reason}"
            transport = UrllibGithubLandingTransport(reader.token)
        try:
            runs = await self._read_runs(transport, request.repo)
        except (_RunListUnreadError, GithubLandingTransportError) as exc:
            _log.error(
                "superseded-run sweep %s: run list unread: %s", request.repo, exc
            )
            unread = ModelSupersededRunSweepResult(
                correlation_id=request.correlation_id,
                repo=request.repo,
                dry_run=request.dry_run,
                runs_read=0,
                read_error=str(exc),
                reader_identity=reader_identity,
            )
            await self._publish_result(unread)
            return unread
        queues = [
            await self._read_queue(transport, request.repo, base)
            for base in merge_group_bases(runs)
        ]
        line, restart_error = await self._decide_line(
            transport, request.repo, runs, queues
        )
        selected, restarts = line.cancel, line.restart
        canceller = self._transport
        if canceller is None and (selected or restarts) and not request.dry_run:
            login = await self._credential(_CANCEL_OPERATION, request.repo)
            canceller = UrllibGithubLandingTransport(login.token)
        cancelled: list[ModelSupersededRunCancelledEvent] = []
        refused: list[ModelSupersededRunSkip] = []
        for run in selected:
            if canceller is not None and not request.dry_run:
                status, detail = await self._cancel(
                    canceller, request.repo, run.run_id, force=run.forced
                )
                if status != _CANCEL_ACCEPTED:
                    refused.append(
                        ModelSupersededRunSkip(
                            run_id=run.run_id, http_status=status, detail=detail
                        )
                    )
                    continue
            cancelled.append(
                ModelSupersededRunCancelledEvent(
                    correlation_id=request.correlation_id,
                    repo=request.repo,
                    run_id=run.run_id,
                    reason=run.reason,
                    workflow_name=run.workflow_name,
                    event=run.event,
                    head_sha=run.head_sha,
                    pr_number=run.pr_number,
                    current_head_sha=run.current_head_sha,
                    base_branch=run.base_branch,
                    forced=run.forced,
                    dry_run=request.dry_run,
                )
            )
        restarted: list[ModelSupersededRunRestart] = []
        not_restarted: list[ModelSupersededRunSkip] = []
        for again in restarts:
            if canceller is not None and not request.dry_run:
                status, detail = await self._restart(
                    canceller, request.repo, again.run_id
                )
                if status != _RERUN_ACCEPTED:
                    not_restarted.append(
                        ModelSupersededRunSkip(
                            run_id=again.run_id, http_status=status, detail=detail
                        )
                    )
                    continue
            restarted.append(
                ModelSupersededRunRestart(
                    run_id=again.run_id,
                    workflow_name=again.workflow_name,
                    head_sha=again.head_sha,
                    pr_number=again.pr_numbers[0],
                    run_attempt=again.run_attempt,
                )
            )
        if restart_error:
            _log.warning(
                "superseded-run sweep %s: restart read failed: %s",
                request.repo,
                restart_error,
            )
        _log.info(
            "superseded-run sweep %s: read=%d cancelled=%d refused=%d restarted=%d dry_run=%s reader=%s",
            request.repo,
            len(runs),
            len(cancelled),
            len(refused),
            len(restarted),
            request.dry_run,
            reader_identity,
        )
        result = ModelSupersededRunSweepResult(
            correlation_id=request.correlation_id,
            repo=request.repo,
            dry_run=request.dry_run,
            runs_read=len(runs),
            cancelled=tuple(cancelled),
            not_cancelled=tuple(refused),
            restarted=tuple(restarted),
            not_restarted=tuple(not_restarted),
            restart_read_error=restart_error,
            unjudged_merge_group_runs=unjudged_merge_group_runs(runs, queues),
            reader_identity=reader_identity,
        )
        await self._publish_result(result)
        return result

    async def _publish_result(self, result: ModelSupersededRunSweepResult) -> None:
        """One cancelled event per cancel, then the sweep's completed event.

        A publish failure is logged and never undoes a cancel already sent.
        """
        if self._event_bus is None:
            return
        events: list[tuple[str, BaseModel]] = [
            (self._cancelled_topic, event) for event in result.cancelled
        ]
        events.append((self._completed_topic, result))
        for topic, event in events:
            try:
                await self._event_bus.publish(
                    topic,
                    key=result.repo.encode(),
                    value=event.model_dump_json().encode(),
                )
            except Exception:
                _log.exception("superseded-run sweep: failed to publish on %s", topic)

    async def _credential(self, operation: str, repo: str) -> GithubCredential:
        return await github_credential_async(_CONTRACT_PATH, operation, repo=repo)

    async def _read_runs(
        self, transport: ProtocolRunCancelTransport, repo: str
    ) -> list[ModelWorkflowRunFact]:
        by_id: dict[int, ModelWorkflowRunFact] = {}
        for status in _LIVE_STATUSES:
            facts = await self._read_run_pages(transport, repo, status=status)
            by_id.update({fact.run_id: fact for fact in facts})
        return sorted(by_id.values(), key=lambda r: r.run_id)

    async def _read_run_pages(
        self,
        transport: ProtocolRunCancelTransport,
        repo: str,
        *,
        status: str | None = None,
        head_sha: str | None = None,
    ) -> list[ModelWorkflowRunFact]:
        found: list[ModelWorkflowRunFact] = []
        for page in range(1, _MAX_PAGES + 1):
            count, facts = await self._read_run_page(
                transport, repo, page=page, status=status, head_sha=head_sha
            )
            found += facts
            if count < LIST_PAGE_SIZE:
                break
        return found

    async def _read_run_page(
        self,
        transport: ProtocolRunCancelTransport,
        repo: str,
        *,
        page: int = 1,
        status: str | None = None,
        head_sha: str | None = None,
    ) -> tuple[int, list[ModelWorkflowRunFact]]:
        """One page of the run list: how many entries it held, and those the rules can read."""
        what = f"{status or head_sha} run list page {page}"
        request = workflow_runs_request(
            repo, per_page=LIST_PAGE_SIZE, status=status, head_sha=head_sha
        )
        paged = request.model_copy(update={"path": f"{request.path}&page={page}"})
        response = await transport.send(paged)
        if response.status != 200:
            raise _RunListUnreadError(f"{what}: {response.message()}")
        entries = (response.body or {}).get("workflow_runs")
        if not isinstance(entries, list):
            raise _RunListUnreadError(f"{what}: no workflow_runs")
        facts = [
            ModelWorkflowRunFact.from_github(entry)
            for entry in entries
            if isinstance(entry, dict)
        ]
        return len(entries), [fact for fact in facts if fact is not None]

    async def _decide_line(
        self,
        transport: ProtocolRunCancelTransport,
        repo: str,
        live: list[ModelWorkflowRunFact],
        queues: list[ModelMergeQueueRead],
    ) -> tuple[ModelRunLineDecision, str | None]:
        """The cancels and the restarts, and why a read for a restart failed (None when all were read).

        Such a failed read never stops the cancels: the runs it was for are left as they are.
        """
        error: str | None = None
        cancelled: list[ModelWorkflowRunFact] = []
        try:
            _, cancelled = await self._read_run_page(transport, repo, status=_CANCELLED)
        except (_RunListUnreadError, GithubLandingTransportError) as exc:
            error = str(exc)
        request = ModelRunLineRequest(
            now=self._clock(), live=tuple(live), cancelled=tuple(cancelled)
        )
        first = RUN_LINE.handle(request)
        heads: dict[int, str | None] = {}
        head_runs: list[ModelWorkflowRunFact] = []
        for number in first.changes_to_read:
            try:
                head = await self._live_head(transport, repo, number)
                if head in {
                    r.head_sha for r in first.candidates if r.pr_numbers[0] == number
                }:
                    head_runs += await self._read_run_pages(
                        transport, repo, head_sha=head
                    )
                heads[number] = head
            except (_RunListUnreadError, GithubLandingTransportError) as exc:
                error = error or f"change {number}: {exc}"
        known = request.model_copy(
            update={"live_heads": heads, "head_runs": tuple(head_runs)}
        )
        # A cancelled run at the live head shows that head when no live run does.
        shown = [*live, *RUN_LINE.handle(known).restart]
        live_ids = {run.run_id for run in live}
        superseded = tuple(
            run
            for run in decide_superseded_runs(shown, queues)
            if run.run_id in live_ids
        )
        return (
            RUN_LINE.handle(known.model_copy(update={"superseded": superseded})),
            error,
        )

    async def _live_head(
        self, transport: ProtocolRunCancelTransport, repo: str, number: int
    ) -> str | None:
        """The head of an open pull request; None when it is not open."""
        response = await transport.send(pull_request_request(repo, number))
        if response.status != 200:
            raise _RunListUnreadError(
                f"pull request read: {response.status} {response.message()}"
            )
        body = response.body or {}
        head = body.get("head")
        sha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(sha, str) or not sha:
            raise _RunListUnreadError("pull request read: no head")
        return sha if body.get("state") == "open" else None

    async def _read_queue(
        self, transport: ProtocolRunCancelTransport, repo: str, base: str
    ) -> ModelMergeQueueRead:
        try:
            response = await transport.send(merge_queue_entries_request(repo, base))
        except GithubLandingTransportError:
            return ModelMergeQueueRead(base_branch=base, complete=False)
        if response.status != 200:
            return ModelMergeQueueRead(base_branch=base, complete=False)
        return ModelMergeQueueRead.from_github(base, response.body)

    async def _cancel(
        self,
        transport: ProtocolRunCancelTransport,
        repo: str,
        run_id: int,
        *,
        force: bool,
    ) -> tuple[int, str]:
        request = cancel_run_request(repo, run_id)
        if force:
            path = f"{request.path.removesuffix('/cancel')}/force-cancel"
            request = request.model_copy(update={"path": path})
        return await self._write(transport, request, _CANCEL_ACCEPTED)

    async def _restart(
        self, transport: ProtocolRunCancelTransport, repo: str, run_id: int
    ) -> tuple[int, str]:
        """Start the failed and cancelled jobs again, or the whole run when GitHub refuses that."""
        request = rerun_failed_jobs_request(repo, run_id)
        status, detail = await self._write(transport, request, _RERUN_ACCEPTED)
        if status in (0, _RERUN_ACCEPTED):  # 0: no answer, so it may have started
            return status, detail
        whole = request.path.removesuffix("-failed-jobs")
        return await self._write(
            transport, request.model_copy(update={"path": whole}), _RERUN_ACCEPTED
        )

    @staticmethod
    async def _write(
        transport: ProtocolRunCancelTransport,
        request: ModelGithubHttpRequest,
        accepted: int,
    ) -> tuple[int, str]:
        """(HTTP status, "" when accepted or else why not); status 0 when no answer came."""
        try:
            response = await transport.send(request)
        except GithubLandingTransportError as exc:
            return 0, str(exc)
        return (
            response.status,
            "" if response.status == accepted else response.message(),
        )
