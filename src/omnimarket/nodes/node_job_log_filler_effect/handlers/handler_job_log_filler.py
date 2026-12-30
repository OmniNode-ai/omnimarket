# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT: fill the job-log cache from the merge-relevant runs of open pull requests (OMN-23032).

A merge-relevant run is a job of an open pull request's *current* head that decides its
merge: a red job, or a job the overlay names. They come from the PR watcher's state (the
mirror lanes read), never from the GitHub API. One reader call fetches each run's log
into the gateway's job-log cache, after a cache-only probe that skips a log already held,
so a pass makes one GitHub read per missing log and none for a log it holds. Lane
``job-log`` reads then answer from the cache.

A run with no pull request (scheduled or on the default branch) is not in that state. For
the workflows the overlay's ``scheduled_workflows`` names, the pass lists the newest failed
runs and their jobs through the gateway's ``workflow_runs`` and ``run_jobs`` reads and fills
the failed jobs' logs the same way.

Distinct from node_repo_state_query_effect (OMN-23033), whose ``job_log`` want answers a
job's *record* from the same watcher state: that node never fetches a log.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
import time
from collections.abc import Callable, Collection, Mapping, MutableMapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_github_gateway_io import (
    MAX_LOG_TAIL_BYTES,
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelJobLogTailResult,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_github_repo_gateway import (
    cache_policy,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_job_log_readers import (
    BusJobLogReader,
    GatewayRoute,
    InMemoryJobLogReader,
    build_gateway_reader,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
    RedFactsStore,
    build_record,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    EnumJobLogFillOutcome,
    EnumJobLogFillReason,
    EnumJobLogFillStatus,
    ModelJobLogFillerOverlay,
    ModelJobLogFillItem,
    ModelJobLogFillRequest,
    ModelJobLogFillResult,
    ModelJobLogHold,
    ModelMergeRelevantRun,
    ModelScheduledWorkflow,
)
from omnimarket.nodes.node_job_log_filler_effect.protocols.protocol_job_log_reader import (
    JobLogCacheMissError,
    JobLogNotFoundError,
    ProtocolBatchProbe,
    ProtocolJobLogReader,
)

_HANDLER_ID = "node_job_log_filler_effect"
_PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target", "merge_group"})
_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})


def load_overlay(path: Path | None = None) -> ModelJobLogFillerOverlay:
    import yaml

    explicit = yaml.safe_load(path.read_text(encoding="utf-8")) if path else None
    return load_structured_overlay(
        OVERLAY_ID,
        ModelJobLogFillerOverlay,
        explicit=explicit,
        file_env=OVERLAY_FILE_ENV,
    )


def build_reader(
    overlay: ModelJobLogFillerOverlay, profile_name: str | None
) -> ProtocolJobLogReader:
    """The reader of the named profile, every setting from the overlay."""
    profile = overlay.profile(profile_name)
    if profile.kind == "kafka":
        if profile.lane is None:
            raise ValueError("a kafka profile names its lane")
        return BusJobLogReader(
            lane=profile.lane,
            timeout_seconds=overlay.reply_timeout_seconds,
            tail_bytes=overlay.reply_tail_bytes,
        )
    policy = cache_policy()
    assert policy.root is not None
    return InMemoryJobLogReader(
        policy.root,
        ttl_seconds=policy.ttl_seconds,
        tail_bytes=overlay.reply_tail_bytes,
    )


def _workflow_failed_jobs(
    read: GatewayRoute, entry: ModelScheduledWorkflow
) -> list[tuple[str, ModelMergeRelevantRun]]:
    """(completed_at, run) for each failed job of the workflow's newest failed runs with no pull request."""
    listed = read(
        ModelGithubGatewayRequest(
            operation=EnumGithubGatewayOperation.WORKFLOW_RUNS,
            repo=entry.repo,
            workflow=entry.workflow,
            branch=entry.default_branch,
            status="failure",
            limit=entry.max_runs,
        )
    )
    if not isinstance(listed, ModelWorkflowRunsResult):
        raise TypeError(f"gateway workflow_runs answered {type(listed).__name__}")
    found: list[tuple[str, ModelMergeRelevantRun]] = []
    for workflow_run in listed.runs:
        if workflow_run.event in _PULL_REQUEST_EVENTS:
            continue
        jobs = read(
            ModelGithubGatewayRequest(
                operation=EnumGithubGatewayOperation.RUN_JOBS,
                repo=entry.repo,
                run_id=workflow_run.id,
            )
        )
        if not isinstance(jobs, ModelRunJobsResult):
            raise TypeError(f"gateway run_jobs answered {type(jobs).__name__}")
        found.extend(
            (
                job.completed_at or "",
                ModelMergeRelevantRun(
                    repo=entry.repo,
                    run_id=workflow_run.id,
                    head_sha=workflow_run.head_sha,
                    job_name=job.name,
                    job_id=job.id,
                    reason=EnumJobLogFillReason.SCHEDULED,
                ),
            )
            for job in jobs.jobs
            if job.conclusion in _FAILED_CONCLUSIONS
        )
    return found


def _with_scheduled(
    pr_runs: list[ModelMergeRelevantRun],
    scheduled: list[tuple[str, ModelMergeRelevantRun]],
) -> list[ModelMergeRelevantRun]:
    """Red pull request jobs, then scheduled jobs (newest first), then named jobs; each job id once."""
    newest = sorted(scheduled, key=lambda item: item[0], reverse=True)
    ordered = [
        *(r for r in pr_runs if r.reason is EnumJobLogFillReason.RED),
        *(run for _, run in newest),
        *(r for r in pr_runs if r.reason is not EnumJobLogFillReason.RED),
    ]
    unique: dict[int, ModelMergeRelevantRun] = {}
    for run in ordered:
        unique.setdefault(run.job_id, run)
    return list(unique.values())


def _record_text(
    reader: ProtocolJobLogReader,
    run: ModelMergeRelevantRun,
    tail: ModelJobLogTailResult,
    overlay: ModelJobLogFillerOverlay,
) -> str:
    """The log the record is built from: the end of the log in cache-only windows, not just its last one.

    A job with a service container ends its log with that container's output, so the last window
    alone holds none of the failing step (OMN-23832). The windows are read from the cache the fill
    just wrote, so no GitHub read is made; a window that cannot be read leaves the tail as it was.
    """
    if tail.start_offset == 0:
        return tail.text
    start = max(0, tail.total_bytes - overlay.red_facts_max_log_bytes)
    if start >= tail.start_offset:
        return tail.text
    parts: list[str] = []
    offset = start
    try:
        while offset < tail.total_bytes:
            length = min(MAX_LOG_TAIL_BYTES, tail.total_bytes - offset)
            window = reader.read(
                run.repo,
                run.job_id,
                cache_only=True,
                offset_bytes=offset,
                length_bytes=length,
            )
            parts.append(window.text)
            offset += length
    except Exception:
        return tail.text
    return "".join(parts)


class WatcherStateStaleError(ValueError):
    """The watcher state's ``last_tick`` is older than the overlay's ``max_state_age_seconds`` (OMN-27139)."""

    def __init__(self, path: str, age_seconds: int, bound: int) -> None:
        super().__init__(
            f"the PR watcher state {path} is {age_seconds} s old (last_tick), "
            f"over max_state_age_seconds {bound}; its writer has stopped"
        )
        self.path = path
        self.age_seconds = age_seconds


def read_watcher_state(
    overlay: ModelJobLogFillerOverlay, now: float | None = None
) -> Mapping[str, Any]:
    path = os.environ.get(overlay.watcher_state_env, "").strip()
    if not path:
        raise ValueError(
            f"the overlay names {overlay.watcher_state_env} for the PR watcher state, "
            "and it is unset on this host"
        )
    state: Mapping[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    bound = overlay.max_state_age_seconds
    if bound is not None:
        stamp = state.get("last_tick")
        try:
            ticked = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(
                f"the PR watcher state {path} has no readable last_tick ({stamp!r})"
            ) from None
        if ticked.tzinfo is None:
            ticked = ticked.replace(tzinfo=UTC)
        age = max(0, int((time.time() if now is None else now) - ticked.timestamp()))
        if age > bound:
            raise WatcherStateStaleError(path, age, bound)
    return state


def read_owned_prs(overlay: ModelJobLogFillerOverlay) -> frozenset[str]:
    """The ``owner/name#number`` pull requests holding a live CLAIM or a handoff, from the file the overlay names.

    An unset overlay key, an unset variable or an unreadable file is no ownership ordering, never a failed pass.
    """
    if overlay.owned_prs_file_env is None:
        return frozenset()
    path = os.environ.get(overlay.owned_prs_file_env, "").strip()
    if not path:
        return frozenset()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return frozenset(str(x).lower() for x in raw)
    except (OSError, ValueError, TypeError):
        return frozenset()


def select_merge_relevant_runs(
    state: Mapping[str, Any],
    overlay: ModelJobLogFillerOverlay,
    repos: tuple[str, ...] = (),
    owned: Collection[str] = (),
) -> tuple[list[ModelMergeRelevantRun], int]:
    """The runs that decide a merge, and how many pull requests had a stale CI record.

    Open pull requests, drafts included, whose CI record is of their current head. A red job
    is read whatever the pull request's class or draft state, because a lane reading its own
    draft's red logs is the reader the cache serves; named jobs stay limited to the overlay's
    classes. Per job name the latest completed attempt's id is the one read: the
    watcher keeps the job id of each name in ``ci.detail``.

    The list is ordered for the per-pass cap: red jobs before named ones, and within each the
    most recently completed first. Within red jobs, those of a pull request in ``owned`` (a live CLAIM or a
    handoff: a lane is about to read that log) come before the rest. A backlog of old reds (a first pass over every open pull
    request) therefore never holds a fresh failure behind it; the fresh failure is filled in
    the pass after it appears.
    """
    wanted = {r.lower() for r in repos}
    ranked: list[tuple[int, str, ModelMergeRelevantRun]] = []
    owned_keys = {o.lower() for o in owned}
    stale = 0
    for record in (state.get("prs") or {}).values():
        facts = record.get("facts") or {}
        ci = record.get("ci")
        if facts.get("state") != "OPEN" or not ci:
            continue
        in_classes = record.get("cls") in overlay.pr_classes
        repo = f"{overlay.github_owner}/{facts['repo']}"
        if wanted and repo.lower() not in wanted:
            continue
        if ci.get("sha") != facts.get("head_sha"):
            stale += 1
            continue
        latest: dict[str, tuple[str, int]] = {}
        for name, job_id, completed_at in ci.get("detail") or []:
            if not str(job_id).isdigit():
                continue
            if name not in latest or completed_at >= latest[name][0]:
                latest[name] = (completed_at, int(job_id))
        red = set(ci.get("red") or [])
        for name, (completed_at, job_id) in sorted(latest.items()):
            reason = (
                EnumJobLogFillReason.RED
                if name in red
                else EnumJobLogFillReason.NAMED
                if in_classes and name in overlay.always_job_names
                else None
            )
            if reason is None:
                continue
            ranked.append(
                (
                    0 if reason is EnumJobLogFillReason.RED else 1,
                    str(completed_at),
                    ModelMergeRelevantRun(
                        repo=repo,
                        pr_number=int(facts["number"]),
                        head_sha=str(facts["head_sha"]),
                        job_name=name,
                        job_id=job_id,
                        reason=reason,
                    ),
                )
            )
    # Stable order: newest completion first, then owned before unowned, then red before named.
    ranked.sort(key=lambda item: item[1], reverse=True)
    ranked.sort(
        key=lambda item: f"{item[2].repo}#{item[2].pr_number}".lower() not in owned_keys
    )
    ranked.sort(key=lambda item: item[0])
    return [run for _, _, run in ranked], stale


class HandlerJobLogFiller:
    """EFFECT: one pass reads the watcher state and fills the cache, one reader call per run."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(
        self,
        *,
        overlay: ModelJobLogFillerOverlay | None = None,
        reader_factory: Callable[[str | None], ProtocolJobLogReader] | None = None,
        state_reader: Callable[[], Mapping[str, Any]] | None = None,
        held: MutableMapping[int, float] | None = None,
        not_found: MutableMapping[int, ModelJobLogHold] | None = None,
        clock: Callable[[], float] = time.time,
        record_store: RedFactsStore | None = None,
        owned_reader: Callable[[], Collection[str]] | None = None,
        gateway_reader: GatewayRoute | None = None,
    ) -> None:
        self._gateway_reader = gateway_reader
        self._owned_reader = owned_reader
        self._record_store = record_store
        self._held: MutableMapping[int, float] = {} if held is None else held
        self._not_found: MutableMapping[int, ModelJobLogHold] = (
            {} if not_found is None else not_found
        )
        self._clock = clock
        self._overlay = overlay
        self._reader_factory = reader_factory
        self._state_reader = state_reader

    @property
    def held(self) -> MutableMapping[int, float]:
        """Job id -> when a pass last confirmed its log cached; the tick keeps it between passes."""
        return self._held

    @property
    def not_found(self) -> MutableMapping[int, ModelJobLogHold]:
        """Job id -> when a pass last saw its log answered HTTP 404 and why; the tick keeps it between passes."""
        return self._not_found

    @property
    def overlay(self) -> ModelJobLogFillerOverlay:
        if self._overlay is None:
            self._overlay = load_overlay()
        return self._overlay

    def _discover_scheduled(
        self, request: ModelJobLogFillRequest, deadline: float
    ) -> tuple[list[tuple[str, ModelMergeRelevantRun]], list[str], bool]:
        """The named workflows' failed jobs, the listings that failed, and whether the pass budget cut it short."""
        overlay = self.overlay
        wanted = {r.lower() for r in request.repos}
        entries = [
            e
            for e in overlay.scheduled_workflows
            if not wanted or e.repo.lower() in wanted
        ]
        found: list[tuple[str, ModelMergeRelevantRun]] = []
        errors: list[str] = []
        if not entries:
            return found, errors, False
        read = self._gateway_reader
        if read is None:
            profile = overlay.profile(request.profile)
            if profile.kind == "kafka" and profile.lane is None:
                raise ValueError("a kafka profile names its lane")
            read = build_gateway_reader(
                lane=profile.lane if profile.kind == "kafka" else None,
                timeout_seconds=overlay.reply_timeout_seconds,
            )
        for entry in entries:
            if self._clock() >= deadline:
                return found, errors, True
            try:
                found.extend(_workflow_failed_jobs(read, entry))
            except Exception as exc:
                errors.append(
                    f"{entry.repo} {entry.workflow}: {type(exc).__name__}: {exc}"[:500]
                )
        return found, errors, False

    def fill(self, request: ModelJobLogFillRequest) -> ModelJobLogFillResult:
        overlay = self.overlay
        overlay.profile(request.profile)  # an unknown profile refuses before any read
        profile_name = request.profile or overlay.default_profile
        try:
            state = (
                self._state_reader()
                if self._state_reader
                else read_watcher_state(overlay, self._clock())
            )
            reader = (
                self._reader_factory(request.profile)
                if self._reader_factory
                else build_reader(overlay, request.profile)
            )
            store = self._record_store or RedFactsStore.from_overlay(overlay)
        except Exception as exc:
            stale_exc = exc if isinstance(exc, WatcherStateStaleError) else None
            return ModelJobLogFillResult(
                correlation_id=request.correlation_id,
                status=EnumJobLogFillStatus.FAILED,
                profile=profile_name,
                considered=0,
                filled=0,
                already_cached=0,
                failed=0,
                deferred=0,
                stale_skipped=0,
                state_file=stale_exc.path if stale_exc else None,
                state_age_seconds=stale_exc.age_seconds if stale_exc else None,
                error=f"{type(exc).__name__}: {exc}"[-2000:],
            )
        owned = self._owned_reader() if self._owned_reader else read_owned_prs(overlay)
        runs, stale = select_merge_relevant_runs(state, overlay, request.repos, owned)
        owned_first = sum(
            1
            for r in runs
            if r.reason is EnumJobLogFillReason.RED
            and f"{r.repo}#{r.pr_number}".lower() in {o.lower() for o in owned}
        )
        now = self._clock()
        deadline = now + overlay.pass_budget_seconds
        scheduled, scheduled_errors, budget_exhausted = self._discover_scheduled(
            request, deadline
        )
        runs = _with_scheduled(runs, scheduled)
        cap = min(
            overlay.max_reads_per_pass, request.max_reads or overlay.max_reads_per_pass
        )
        # One worker takes one run at a time, newest failure first: it probes the cache, and on a miss reads the
        # log at once, so the newest failures are filled before any older run is probed. Two bounds end the work:
        # the read cap (GitHub reads) and the pass budget (wall clock; a probe over the bus is a round trip the
        # gateway answers one at a time, measured 2026-11-09 on h051 at a median 2.4 s with six readers, so
        # probing 886 runs before the first fill never ended inside the unit's limit). A run the pass did not
        # reach is deferred and is the next pass's first work, because the held memo skips what this one confirmed.
        items: list[ModelJobLogFillItem] = []
        lock = threading.Lock()
        live_reads = 0
        deferred = 0
        memo = self._held
        records_written = 0
        records_failed = 0
        record_stamp = datetime.fromtimestamp(now, UTC)

        def needs_record(run: ModelMergeRelevantRun) -> bool:
            """A red job with no record yet; its log is read again even when the memo holds it."""
            return (
                run.reason is EnumJobLogFillReason.RED
                and run.pr_number is not None
                and not store.has(run.repo, run.pr_number, run.head_sha, run.job_id)
            )

        remembered = [
            r
            for r in runs
            if now - memo.get(r.job_id, -math.inf) < overlay.reprobe_seconds
            and not needs_record(r)
        ]
        remembered_ids = {r.job_id for r in remembered}
        # A job whose log the gateway answered HTTP 404 recently enough is not probed again
        # until the overlay's hold interval has passed: the answer would be the same 404, and
        # one read per run per pass is the budget the pass has. No setting, no hold.
        hold_seconds = overlay.not_found_hold_seconds
        parked = (
            [
                r
                for r in runs
                if r.job_id in self._not_found
                and r.job_id not in remembered_ids
                and now - self._not_found[r.job_id].held_at < hold_seconds
            ]
            if hold_seconds is not None
            else []
        )
        parked_ids = {r.job_id for r in parked}
        to_probe = [
            r
            for r in runs
            if r.job_id not in remembered_ids and r.job_id not in parked_ids
        ]
        items.extend(
            ModelJobLogFillItem(run=r, outcome=EnumJobLogFillOutcome.ALREADY_CACHED)
            for r in remembered
        )
        items.extend(
            ModelJobLogFillItem(
                run=r,
                outcome=EnumJobLogFillOutcome.HELD_NOT_FOUND,
                error=self._not_found[r.job_id].cause,
            )
            for r in parked
        )

        def record(run: ModelMergeRelevantRun, log: ModelJobLogTailResult) -> None:
            nonlocal records_written, records_failed
            if run.pr_number is None:
                return
            try:
                store.write(
                    build_record(
                        repo=run.repo,
                        pr_number=run.pr_number,
                        head_sha=run.head_sha,
                        job_name=run.job_name,
                        job_id=run.job_id,
                        text=_record_text(reader, run, log, overlay),
                        total_bytes=log.total_bytes,
                        cache_path=reader.cache_path,
                        overlay=overlay,
                        now=record_stamp,
                    )
                )
                with lock:
                    records_written += 1
            except Exception:
                with lock:
                    records_failed += 1

        def work(
            run: ModelMergeRelevantRun, probed_miss: bool = False
        ) -> ModelJobLogFillItem | None:
            nonlocal live_reads, deferred, budget_exhausted
            tail = overlay.red_facts_tail_bytes if needs_record(run) else None
            with lock:
                if self._clock() >= deadline:
                    budget_exhausted = True
                    deferred += 1
                    return None
            if not probed_miss:
                try:
                    cached = reader.read(
                        run.repo, run.job_id, cache_only=True, tail_bytes=tail
                    )
                    if tail is not None:
                        record(run, cached)
                    return ModelJobLogFillItem(
                        run=run,
                        outcome=EnumJobLogFillOutcome.ALREADY_CACHED,
                        total_bytes=cached.total_bytes,
                    )
                except JobLogCacheMissError:
                    pass
                except Exception as exc:
                    return self._failed(run, exc)
            with lock:
                if live_reads >= cap:
                    deferred += 1
                    return None
                live_reads += 1
            try:
                filled = reader.read(
                    run.repo, run.job_id, cache_only=False, tail_bytes=tail
                )
            except JobLogNotFoundError as exc:
                # The first 404 still counts failed once; the hold starts here so the next
                # pass parks the job instead of reading the same missing log again.
                if overlay.not_found_hold_seconds is not None:
                    with lock:
                        self._not_found[run.job_id] = ModelJobLogHold(
                            held_at=now,
                            cause=f"{type(exc).__name__}: {exc}"[-500:],
                        )
                return self._failed(run, exc)
            except Exception as exc:
                return self._failed(run, exc)
            if tail is not None:
                record(run, filled)
            return ModelJobLogFillItem(
                run=run,
                outcome=EnumJobLogFillOutcome.FILLED,
                total_bytes=filled.total_bytes,
            )

        def probe_batch(
            batch: list[ModelMergeRelevantRun],
        ) -> tuple[list[ModelJobLogFillItem], list[ModelMergeRelevantRun]]:
            """One round trip for the batch: hits become items, misses go on to a fill."""
            nonlocal deferred, budget_exhausted
            assert isinstance(reader, ProtocolBatchProbe)
            with lock:
                if self._clock() >= deadline:
                    budget_exhausted = True
                    deferred += len(batch)
                    return [], []
            tails = {
                r.job_id: overlay.red_facts_tail_bytes if needs_record(r) else None
                for r in batch
            }
            try:
                found = reader.probe_many(
                    [(r.repo, r.job_id, tails[r.job_id]) for r in batch]
                )
            except Exception as exc:
                return [self._failed(r, exc) for r in batch], []
            hits: list[ModelJobLogFillItem] = []
            misses: list[ModelMergeRelevantRun] = []
            for r in batch:
                got = found.get(r.job_id)
                if got is None:
                    misses.append(r)
                    continue
                if tails[r.job_id] is not None:
                    record(r, got)
                hits.append(
                    ModelJobLogFillItem(
                        run=r,
                        outcome=EnumJobLogFillOutcome.ALREADY_CACHED,
                        total_bytes=got.total_bytes,
                    )
                )
            return hits, misses

        with ThreadPoolExecutor(max_workers=overlay.reader_concurrency) as pool:
            if isinstance(reader, ProtocolBatchProbe):
                size = overlay.probe_batch_size
                batches = [
                    to_probe[i : i + size] for i in range(0, len(to_probe), size)
                ]
                to_fill: list[ModelMergeRelevantRun] = []
                for hits, misses in pool.map(probe_batch, batches):
                    items.extend(hits)
                    to_fill.extend(misses)
                items.extend(
                    i
                    for i in pool.map(lambda r: work(r, True), to_fill)
                    if i is not None
                )
            else:
                items.extend(i for i in pool.map(work, to_probe) if i is not None)
        # What this pass confirmed held is remembered, what it did not is forgotten, and a job no longer
        # in play is dropped, so the memo never outgrows the open pull requests.
        confirmed = {
            i.run.job_id
            for i in items
            if i.outcome is not EnumJobLogFillOutcome.FAILED
            and i.outcome is not EnumJobLogFillOutcome.HELD_NOT_FOUND
        }
        current = {r.job_id for r in runs}
        for job_id in [j for j in memo if j not in current or j not in confirmed]:
            del memo[job_id]
        # A 404 hold ends when its job is no longer merge-relevant, or when a pass read the
        # log for real again (filled or found cached), so the holds never outgrow the runs.
        for job_id in [
            j for j in self._not_found if j not in current or j in confirmed
        ]:
            del self._not_found[job_id]
        for job_id in confirmed - remembered_ids:
            memo[job_id] = now
        filled = sum(i.outcome is EnumJobLogFillOutcome.FILLED for i in items)
        cached = sum(i.outcome is EnumJobLogFillOutcome.ALREADY_CACHED for i in items)
        failed = sum(i.outcome is EnumJobLogFillOutcome.FAILED for i in items)
        status = (
            EnumJobLogFillStatus.COMPLETED
            if not failed and not scheduled_errors
            else EnumJobLogFillStatus.FAILED
            if not (filled or cached)
            else EnumJobLogFillStatus.PARTIAL
        )
        return ModelJobLogFillResult(
            correlation_id=request.correlation_id,
            status=status,
            profile=profile_name,
            watcher_tick=str(state.get("last_tick"))
            if state.get("last_tick")
            else None,
            cache_path=reader.cache_path,
            considered=len(runs),
            filled=filled,
            already_cached=cached,
            failed=failed,
            deferred=deferred,
            held_not_found=sum(
                i.outcome is EnumJobLogFillOutcome.HELD_NOT_FOUND for i in items
            ),
            budget_exhausted=budget_exhausted,
            stale_skipped=stale,
            records_written=records_written,
            records_failed=records_failed,
            owned_first=owned_first,
            scheduled_errors=tuple(scheduled_errors),
            items=tuple(items),
        )

    @staticmethod
    def _failed(run: ModelMergeRelevantRun, exc: Exception) -> ModelJobLogFillItem:
        return ModelJobLogFillItem(
            run=run,
            outcome=EnumJobLogFillOutcome.FAILED,
            error=f"{type(exc).__name__}: {exc}"[-2000:],
        )

    async def handle(self, request: ModelJobLogFillRequest) -> ModelHandlerOutput[None]:
        """Run one pass off the event loop and emit its typed result as the terminal event."""
        result = await asyncio.to_thread(self.fill, request)
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id=_HANDLER_ID,
            events=(result,),
        )


__all__ = [
    "HandlerJobLogFiller",
    "WatcherStateStaleError",
    "build_reader",
    "load_overlay",
    "read_owned_prs",
    "read_watcher_state",
    "select_merge_relevant_runs",
]
