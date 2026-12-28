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
last finished result, the started sweep's id) goes through the state store seam.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from importlib.resources import files
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.models.superseded_run.model_superseded_run_sweep_shadow import (
    ModelSupersededRunSweepShadowRecord,
    ModelSupersededRunSweepShadowRow,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
    ModelSupersededRunSweepStepResult,
    ModelSweepOutcome,
    ModelSweepRun,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.protocols import (
    ProtocolSweepClock,
    ProtocolSweepProcesses,
    ProtocolSweepRunner,
    ProtocolSweepStateStore,
    ProtocolSweepToken,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.protocols.sweep_adapters import (
    CancelNodeStarter,
    ContractSecretToken,
    InMemorySweepStateStore,
    InProcessSweeps,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

KIND_SWEEP = "superseded_run_sweep"
KIND_CANCEL = "superseded_run_cancel"
KEY_MEMO = "superseded-sweep"
KEY_RESULT = "superseded-sweep-result"
KEY_PID = "superseded-sweep-pid"
MIN_RUN_S: float = yaml.safe_load(
    (
        files("omnimarket.nodes.node_superseded_run_sweep_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["sweep_step_bounds"]["min_run_s"]


class HandlerSupersededRunSweep:
    """EFFECT: start one superseded-run sweep per repository a tick, under a budget."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container
        self._own: dict[type[Any], Any] = {}

    def _port(self, protocol: type[Any], default: Callable[[], Any]) -> Any:
        """The container's adapter; with none registered, one kept by this handler."""
        registered = self._container.get_service_optional(protocol)
        if registered is not None:
            return registered
        if protocol not in self._own:
            self._own[protocol] = default()
        return self._own[protocol]

    def _runner(self) -> ProtocolSweepRunner:
        runner: ProtocolSweepRunner = self._port(ProtocolSweepRunner, CancelNodeStarter)
        return runner

    def _store(self) -> ProtocolSweepStateStore:
        store: ProtocolSweepStateStore = self._port(
            ProtocolSweepStateStore, InMemorySweepStateStore
        )
        return store

    def _sweeps(self) -> ProtocolSweepProcesses:
        sweeps: ProtocolSweepProcesses = self._port(
            ProtocolSweepProcesses, InProcessSweeps
        )
        return sweeps

    async def _token(self) -> str:
        source: ProtocolSweepToken = self._port(ProtocolSweepToken, ContractSecretToken)
        return await source.token()

    def _now(self) -> float:
        clock: ProtocolSweepClock = self._port(ProtocolSweepClock, lambda: time)
        return clock.monotonic()

    async def drain(self) -> None:
        """Wait for the sweeps this handler started."""
        await self._sweeps().drain()

    async def handle(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepStepResult:
        """The tick's part: record the last finished sweep once, start one when none lives."""
        out: list[ModelSweepOutcome] = []
        res = await self._store().read(KEY_RESULT)
        if isinstance(res, dict):
            for row in res.get("outcomes") or ():
                if isinstance(row, dict):
                    out.append(
                        ModelSweepOutcome(**{**row, "sweep_tick": res.get("tick")})
                    )
            await self._store().delete(KEY_RESULT)
        pid_rec = await self._store().read(KEY_PID)
        if isinstance(pid_rec, dict) and self._sweeps().alive(
            int(pid_rec.get("pid") or 0)
        ):
            return ModelSupersededRunSweepStepResult(outcomes=tuple(out))
        if not request.heads:
            return ModelSupersededRunSweepStepResult(outcomes=tuple(out))
        pid = self._sweeps().start(self.finish(request))
        await self._store().write(KEY_PID, {"pid": pid, "tick": request.tick})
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
        await self._store().write(
            KEY_RESULT,
            {
                "tick": request.tick,
                "outcomes": [o.model_dump(exclude_none=True) for o in result.outcomes],
            },
        )
        return result

    async def shadow(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepShadowRecord:
        """One dry-run sweep, answered as the tick's shadow record (OMN-27690)."""
        result = await self.sweep(request.model_copy(update={"dry_run": True}))
        return ModelSupersededRunSweepShadowRecord(
            tick=request.tick,
            step_key="",
            status="ran",
            repositories=len(request.heads),
            rows=tuple(
                ModelSupersededRunSweepShadowRow(
                    kind=o.kind, outcome=o.outcome, subject=o.subject
                )
                for o in result.outcomes
            ),
        )

    async def sweep(
        self, request: ModelSupersededRunSweepStepRequest
    ) -> ModelSupersededRunSweepStepResult:
        """Cancel what a later push or a queue exit left behind, once per repository."""
        heads = request.heads
        if not heads:
            return ModelSupersededRunSweepStepResult()
        prev = await self._store().read(KEY_MEMO) or {}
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
            await self._store().write(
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
        if not await self._token():
            why = (
                "GITHUB_TOKEN unresolved: the node's contract secret GITHUB_TOKEN "
                "resolved to no value"
            )
            await save(tried=len(due), reason=why)
            return self._one(KIND_SWEEP, "error", repos=tuple(due), detail=why)

        started_at = self._now()
        queue = list(due)
        results: dict[str, ModelSweepRun] = {}
        running: dict[asyncio.Task[ModelSweepRun], tuple[str, float]] = {}
        failed_at = ""
        while queue or running:
            while queue and len(running) < request.workers and not failed_at:
                left = request.budget_s - (self._now() - started_at)
                first = not results and not running
                if left < MIN_RUN_S and not first:
                    break
                slug = queue.pop(0)
                timeout = min(request.run_timeout_s, max(left, MIN_RUN_S))
                running[
                    asyncio.ensure_future(
                        self._runner().run(slug, timeout, dry_run=request.dry_run)
                    )
                ] = (
                    slug,
                    timeout,
                )
            if not running:
                break
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for fut in done:
                slug, timeout = running.pop(fut)
                run = fut.result()
                if run.timed_out and timeout < request.run_timeout_s:
                    # the tick's budget cut the run short, not the node
                    run = run.model_copy(update={"capped": True, "failure": ""})
                results[slug] = run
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
