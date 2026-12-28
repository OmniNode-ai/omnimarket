# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Live node-dispatch adapter for pr_lifecycle_fix_effect.

Spawns detached workers for PR review-fix flows.
Review-fix now dispatches the real ``node_pr_polish`` CLI so the node owns
repo/worktree resolution and result persistence. Related: OMN-9284, OMN-10180.

The number of live workers is capped (OMN-27589): each one is a separate Python
process, so an uncapped sweep can exhaust the memory of the container that runs
it. The cap is ``config.max_live_workers`` of the node contract, overridden by
the ``pr_polish_dispatch`` document of the settings store.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_pr_lifecycle_fix_effect.models.model_polish_dispatch import (
    ModelPolishDispatchRefused,
    ModelPolishDispatchSettings,
    ModelPolishDispatchSettingsOverride,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

logger = logging.getLogger(__name__)

OVERLAY_ID = "pr_polish_dispatch"
NODE_PACKAGE = "omnimarket.nodes.node_pr_lifecycle_fix_effect"


def load_polish_dispatch_settings(
    store: ProtocolOverlayStore | None = None,
) -> ModelPolishDispatchSettings:
    """The settings in force now. Read on every call, so a changed setting needs no deploy."""
    contract = files(NODE_PACKAGE) / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    default = ModelPolishDispatchSettings.model_validate(document["config"])
    override = load_store_setting(
        OVERLAY_ID,
        ModelPolishDispatchSettingsOverride,
        store=store,
        default=ModelPolishDispatchSettingsOverride(),
    )
    return ModelPolishDispatchSettings.model_validate(
        {**default.model_dump(), **override.model_dump(exclude_none=True)}
    )


class PolishWorkerPool:
    """The handles of the worker processes started and not yet seen to have ended."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handles: list[object] = []

    def start(self, cap: int, spawn: Callable[[], object]) -> int | None:
        """Call ``spawn`` when under ``cap``; else return the live count and start nothing."""
        with self._lock:
            # poll() also reaps an ended child, so no zombie is left behind.
            self._handles = [h for h in self._handles if _is_running(h)]
            if len(self._handles) >= cap:
                return len(self._handles)
            handle = spawn()
            if callable(getattr(handle, "poll", None)):
                self._handles.append(handle)
            return None


def _is_running(handle: object) -> bool:
    poll = getattr(handle, "poll", None)
    return callable(poll) and poll() is None


# One pool per process: a new adapter is built for each sweep, and the workers of
# an earlier sweep still hold memory.
_PROCESS_WORKER_POOL = PolishWorkerPool()


def _terminate_spawned(proc_handle: object) -> None:
    """Best-effort terminate + kill of a spawned subprocess handle.

    Called from the breadcrumb-write-failure path to prevent a live worker
    from running without a dispatch breadcrumb on disk. Swallows every
    exception: this runs on the error path and must never mask the original
    failure. ``proc_handle`` is typed ``object`` because the spawner seam
    (``ProtocolSubprocessSpawner``) returns ``object``; we duck-type the
    Popen-like methods.
    """
    terminate = getattr(proc_handle, "terminate", None)
    if callable(terminate):
        with contextlib.suppress(Exception):
            terminate()
    wait = getattr(proc_handle, "wait", None)
    if callable(wait):
        with contextlib.suppress(Exception):
            wait(timeout=1.0)
    poll = getattr(proc_handle, "poll", None)
    still_running = True
    if callable(poll):
        with contextlib.suppress(Exception):
            still_running = poll() is None
    if still_running:
        kill = getattr(proc_handle, "kill", None)
        if callable(kill):
            with contextlib.suppress(Exception):
                kill()


@runtime_checkable
class ProtocolSubprocessSpawner(Protocol):
    """Seam that lets tests assert on Popen args without actually spawning."""

    def __call__(
        self,
        argv: list[str],
        *,
        stdout: int,
        stderr: int,
        start_new_session: bool,
        env: dict[str, str] | None,
        cwd: str | None,
    ) -> object: ...


def _default_spawner(
    argv: list[str],
    *,
    stdout: int,
    stderr: int,
    start_new_session: bool,
    env: dict[str, str] | None,
    cwd: str | None,
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        argv,
        stdout=stdout,
        stderr=stderr,
        start_new_session=start_new_session,
        env=env,
        cwd=cwd,
    )


class PrPolishDispatchAdapter:
    """Dispatch market-owned PR polish node workers.

    Each dispatch:
      * Creates ``$ONEX_STATE_DIR/pr-polish/{repo_slug}-{pr}-{run_id}/`` and
        writes a ``dispatch.json`` breadcrumb so subsequent ticks can see that
        a worker was actually spawned (the signal that was missing pre-9284).
      * Spawns an ``omnimarket.nodes.*`` module detached (``start_new_session=True``,
        stdout/stderr redirected to a log file inside the state dir). The
        orchestrator does not block on the worker.
      * Starts nothing, and returns ``ModelPolishDispatchRefused``, when the
        cap on live workers is reached.
    """

    def __init__(
        self,
        *,
        python_bin: str | None = None,
        state_dir: Path | None = None,
        spawner: ProtocolSubprocessSpawner | None = None,
        settings_store: ProtocolOverlayStore | None = None,
    ) -> None:
        self._python_bin = python_bin or sys.executable
        self._state_dir = state_dir or self._resolve_state_dir()
        self._repo_root = Path(__file__).resolve().parents[5]
        self._src_root = self._repo_root / "src"
        self._spawner: ProtocolSubprocessSpawner = spawner or _default_spawner
        self._settings_store = settings_store
        self._pool = _PROCESS_WORKER_POOL

    @staticmethod
    def _resolve_state_dir() -> Path:
        raw = os.environ.get("ONEX_STATE_DIR")
        if not raw:
            raise RuntimeError(
                "ONEX_STATE_DIR is not set; pr_polish dispatch cannot write "
                "breadcrumbs or worker logs. Set ONEX_STATE_DIR before invoking."
            )
        return Path(raw)

    async def dispatch_review_fix(
        self, repo: str, pr_number: int, ticket_id: str | None
    ) -> str | ModelPolishDispatchRefused:
        cap = load_polish_dispatch_settings(self._settings_store).max_live_workers
        dispatched: list[str] = []

        def _spawn() -> object:
            message, handle = self._spawn_review_fix(repo, pr_number, ticket_id)
            dispatched.append(message)
            return handle

        live_workers = self._pool.start(cap, _spawn)
        if live_workers is None:
            return dispatched[0]
        refusal = ModelPolishDispatchRefused(
            repo=repo, pr_number=pr_number, cap=cap, live_workers=live_workers
        )
        logger.warning("pr_polish_dispatch: %s", refusal.describe())
        return refusal

    def _spawn_review_fix(
        self,
        repo: str,
        pr_number: int,
        ticket_id: str | None,
    ) -> tuple[str, object]:
        run_id = uuid.uuid4().hex[:12]
        run_dir = self._make_run_dir(repo, pr_number, run_id)
        log_path = run_dir / "worker.log"
        argv = [
            self._python_bin,
            "-m",
            "omnimarket.nodes.node_pr_polish",
            "--repo",
            repo,
            "--pr-number",
            str(pr_number),
            "--run-dir",
            str(run_dir),
        ]
        if ticket_id:
            argv.extend(["--ticket", ticket_id])
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{self._src_root}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath
            else str(self._src_root)
        )
        handle = self._spawn_process(
            kind="review-fix",
            repo=repo,
            pr_number=pr_number,
            ticket_id=ticket_id,
            run_id=run_id,
            run_dir=run_dir,
            log_path=log_path,
            argv=argv,
            env=env,
            cwd=str(self._repo_root),
        )
        message = f"dispatched review-fix agent on {repo}#{pr_number} run_id={run_id}"
        return message, handle

    def _spawn_process(
        self,
        *,
        kind: str,
        repo: str,
        pr_number: int,
        ticket_id: str | None,
        run_id: str,
        run_dir: Path,
        log_path: Path,
        argv: list[str],
        env: dict[str, str] | None,
        cwd: str | None,
    ) -> object:
        # Spawn first; only write the breadcrumb after the child has actually
        # started. Writing dispatch.json before the spawn would recreate the
        # exact false-positive OMN-9284 set out to eliminate — a later tick
        # would see dispatch.json and assume a worker ran when none did.
        try:
            log_fh = log_path.open("ab")
        except OSError as exc:
            raise RuntimeError(
                f"failed to dispatch {kind} agent on {repo}#{pr_number}: "
                f"could not open log file {log_path}: {exc}"
            ) from exc
        proc_handle: object
        try:
            try:
                proc_handle = self._spawner(
                    argv,
                    stdout=log_fh.fileno(),
                    stderr=log_fh.fileno(),
                    start_new_session=True,
                    env=env,
                    cwd=cwd,
                )
            except OSError as exc:
                raise RuntimeError(
                    f"failed to dispatch {kind} agent on {repo}#{pr_number}: {exc}"
                ) from exc
        finally:
            log_fh.close()

        # Transactionally persist the breadcrumb — if it fails, kill the
        # spawned worker so handler_pr_lifecycle_fix sees an all-or-nothing
        # transition rather than a silent live-worker-without-breadcrumb
        # leak (which would let a later tick spawn a duplicate).
        try:
            self._write_breadcrumb(
                run_dir, kind, repo, pr_number, ticket_id, argv, run_id
            )
        except OSError as exc:
            _terminate_spawned(proc_handle)
            raise RuntimeError(
                f"failed to dispatch {kind} agent on {repo}#{pr_number}: "
                f"breadcrumb write failed, spawned worker killed: {exc}"
            ) from exc

        logger.info(
            "pr_polish_dispatch: kind=%s repo=%s pr=%s run_id=%s state_dir=%s",
            kind,
            repo,
            pr_number,
            run_id,
            run_dir,
        )
        return proc_handle

    def _make_run_dir(self, repo: str, pr_number: int, run_id: str) -> Path:
        slug = repo.replace("/", "-")
        run_dir = self._state_dir / "pr-polish" / f"{slug}-{pr_number}-{run_id}"
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir

    @staticmethod
    def _write_breadcrumb(
        run_dir: Path,
        kind: str,
        repo: str,
        pr_number: int,
        ticket_id: str | None,
        argv: list[str],
        run_id: str,
    ) -> None:
        import json

        payload = {
            "kind": kind,
            "repo": repo,
            "pr_number": pr_number,
            "ticket_id": ticket_id,
            "argv": argv,
            "run_id": run_id,
            "dispatched_at": datetime.now(tz=UTC).isoformat(),
        }
        (run_dir / "dispatch.json").write_text(json.dumps(payload, indent=2))


__all__ = [
    "PolishWorkerPool",
    "PrPolishDispatchAdapter",
    "ProtocolSubprocessSpawner",
    "load_polish_dispatch_settings",
]
