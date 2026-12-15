# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_superseded_run_sweep_effect (OMN-27690).

The landing pass's superseded-run sweep step: a budget, one sweep per repository
holding an open PR, and a liveness read of the sweep a previous tick started. The
rule that selects and cancels runs lives in ``node_superseded_run_cancel_effect``
and nowhere here; this handler only starts that node through the runner seam and
records its answer as rows of kind ``superseded_run_sweep`` (a sweep that did not
run) and ``superseded_run_cancel`` (one per cancelled or refused run). A failed
sweep never stops the tick. State (the memo of each repository's last sweep, the
last finished result, the started sweep's pid) goes through the state store seam.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
    ModelSupersededRunSweepStepResult,
    ModelSweepOutcome,
    ModelSweepRun,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.protocols import (
    ProtocolSweepRunner,
    ProtocolSweepStateStore,
)

KIND_SWEEP = "superseded_run_sweep"
KIND_CANCEL = "superseded_run_cancel"
KEY_MEMO = "superseded-sweep"
KEY_RESULT = "superseded-sweep-result"
KEY_PID = "superseded-sweep-pid"
RUN_TIMEOUT_S = 120.0
MIN_RUN_S = 5.0

Starter = Callable[[ModelSupersededRunSweepStepRequest], Awaitable[int]]


class HandlerSupersededRunSweep:
    """EFFECT: start one superseded-run sweep per repository a tick, under a budget."""

    def __init__(
        self,
        runner: ProtocolSweepRunner,
        store: ProtocolSweepStateStore,
        token_source: Callable[[], str],
        alive: Callable[[int], bool],
        starter: Starter | None,
        clock: Callable[[], float],
    ) -> None:
        self._runner = runner
        self._store = store
        self._token = token_source
        self._alive = alive
        self._starter = starter
        self._clock = clock

    async def handle(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepStepResult:
        """The tick's part: record the last finished sweep once, start one when none lives."""
        out: list[ModelSweepOutcome] = []
        res = await self._store.read(KEY_RESULT)
        if isinstance(res, dict):
            for row in res.get("outcomes") or ():
                if isinstance(row, dict):
                    out.append(
                        ModelSweepOutcome(**{**row, "sweep_tick": res.get("tick")})
                    )
            await self._store.delete(KEY_RESULT)
        pid_rec = await self._store.read(KEY_PID)
        if isinstance(pid_rec, dict) and self._alive(int(pid_rec.get("pid") or 0)):
            return ModelSupersededRunSweepStepResult(outcomes=tuple(out))
        if not request.heads or self._starter is None:
            return ModelSupersededRunSweepStepResult(outcomes=tuple(out))
        pid = await self._starter(request)
        await self._store.write(KEY_PID, {"pid": pid, "tick": request.tick})
        return ModelSupersededRunSweepStepResult(outcomes=tuple(out), started=True)

    async def finish(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepStepResult:
        """The detached sweep: run it and store its rows for the next tick's ``handle``."""
        try:
            result = await self.sweep(request)
        except Exception as exc:  # the stored result still says the sweep failed
            result = ModelSupersededRunSweepStepResult(
                outcomes=(
                    ModelSweepOutcome(
                        kind=KIND_SWEEP,
                        outcome="error",
                        detail=f"{type(exc).__name__}: {exc}"[:300],
                    ),
                )
            )
        await self._store.write(
            KEY_RESULT,
            {
                "tick": request.tick,
                "outcomes": [o.model_dump(exclude_none=True) for o in result.outcomes],
            },
        )
        return result

    async def sweep(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepStepResult:
        """Cancel what a later push or a queue exit left behind, once per repository."""
        heads = request.heads
        if not heads:
            return ModelSupersededRunSweepStepResult()
        prev = await self._store.read(KEY_MEMO) or {}
        seen: dict[str, dict[str, Any]] = {
            str(k): v
            for k, v in (prev.get("repos") or {}).items()
            if isinstance(v, dict)
        }
        prints = {
            slug: hashlib.sha256(
                json.dumps(sorted([str(x) for x in pair] for pair in pairs)).encode()
            ).hexdigest()[:16]
            for slug, pairs in heads.items()
        }
        changed = sorted(s for s in prints if seen.get(s, {}).get("fp") != prints[s])
        due = changed + sorted(
            (s for s in prints if s not in changed),
            key=lambda s: (int(seen.get(s, {}).get("tick") or 0), s),
        )

        async def save(**row: Any) -> None:
            await self._store.write(
                KEY_MEMO,
                {
                    "tick": request.tick,
                    "skipped": False,
                    "tried": 0,
                    "ok": 0,
                    "deferred": 0,
                    "reason": "",
                    **row,
                    "repos": {k: v for k, v in seen.items() if k in prints},
                },
            )

        if (
            prev.get("tick") == request.tick - 1
            and not prev.get("skipped")
            and int(prev.get("tried") or 0) > 0
            and int(prev.get("ok") or 0) == 0
        ):
            why = (
                f"tick {prev.get('tick')} failed for every repository it tried: "
                f"{prev.get('reason') or 'no reason'}"
            )
            await save(skipped=True, reason=why[:400])
            return self._one(KIND_SWEEP, "skipped", repos=tuple(due), detail=why[:500])
        if not self._token():
            why = (
                "GITHUB_TOKEN unresolved: not in the environment and gh auth token gave "
                "none; the node's contract secret is GITHUB_TOKEN"
            )
            await save(tried=len(due), reason=why)
            return self._one(KIND_SWEEP, "error", repos=tuple(due), detail=why)

        started_at = self._clock()
        queue = list(due)
        results: dict[str, ModelSweepRun] = {}
        running: dict[asyncio.Task[ModelSweepRun], str] = {}
        failed_at = ""
        while queue or running:
            while queue and len(running) < request.workers and not failed_at:
                left = request.budget_s - (self._clock() - started_at)
                first = not results and not running
                if left < MIN_RUN_S and not first:
                    break
                slug = queue.pop(0)
                timeout = min(RUN_TIMEOUT_S, max(left, MIN_RUN_S))
                running[asyncio.ensure_future(self._runner.run(slug, timeout))] = slug
            if not running:
                break
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for fut in done:
                slug = running.pop(fut)
                results[slug] = fut.result()
                if self._failure(results[slug]) and not failed_at:
                    failed_at = slug

        capped = [s for s in due if s in results and results[s].capped]
        out: list[ModelSweepOutcome] = []
        ok = 0
        reason = ""
        for slug in (s for s in due if s in results and not results[s].capped):
            run = results[slug]
            failure = self._failure(run)
            if failure:
                reason = reason or f"{slug}: {failure}"
                out.append(
                    ModelSweepOutcome(
                        kind=KIND_SWEEP,
                        outcome="error",
                        subject=slug,
                        elapsed_s=run.elapsed_s,
                        detail=failure[:500],
                    )
                )
                continue
            ok += 1
            seen[slug] = {"fp": prints[slug], "tick": request.tick, "s": run.elapsed_s}
            result = run.result
            assert result is not None  # _failure() names a missing result
            for ev in result.cancelled:
                out.append(
                    ModelSweepOutcome(
                        kind=KIND_CANCEL,
                        outcome="cancelled",
                        subject=slug,
                        elapsed_s=run.elapsed_s,
                        run_id=ev.run_id,
                        reason=str(ev.reason.value),
                        head_sha=ev.head_sha,
                        detail=f"run {ev.run_id}: {ev.reason.value}",
                    )
                )
            for skip in result.not_cancelled:
                out.append(
                    ModelSweepOutcome(
                        kind=KIND_CANCEL,
                        outcome="refused",
                        subject=slug,
                        elapsed_s=run.elapsed_s,
                        run_id=skip.run_id,
                        detail=f"http {skip.http_status}: {skip.detail}"[:240],
                    )
                )
        if failed_at and queue:
            out.append(
                ModelSweepOutcome(
                    kind=KIND_SWEEP,
                    outcome="skipped",
                    repos=tuple(queue),
                    detail=f"stopped after the node failed for {failed_at}; {len(queue)} not tried",
                )
            )
        await save(
            tried=len(results) - len(capped),
            ok=ok,
            deferred=len(capped) + (0 if failed_at else len(queue)),
            cut_short=capped,
            reason=reason[:400],
        )
        return ModelSupersededRunSweepStepResult(outcomes=tuple(out))

    @staticmethod
    def _failure(run: ModelSweepRun) -> str:
        """Why the run failed or ""; a budget cut is no failure."""
        if run.capped:
            return ""
        if run.failure:
            return run.failure
        if run.result is None:
            return "the node returned no cancelled list"
        return run.result.read_error or ""

    @staticmethod
    def _one(
        kind: str, outcome: str, *, repos: tuple[str, ...], detail: str
    ) -> ModelSupersededRunSweepStepResult:
        return ModelSupersededRunSweepStepResult(
            outcomes=(
                ModelSweepOutcome(
                    kind=kind, outcome=outcome, repos=repos, detail=detail
                ),
            )
        )
