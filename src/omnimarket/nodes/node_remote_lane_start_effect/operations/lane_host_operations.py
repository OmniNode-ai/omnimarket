# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The remote-lane start effect's operations: one action on a lane's host through the injected transport.

The transport (ProtocolLaneHostTransport, declared in omnibase_spi) is the only way this
handler reaches a host; every limit, argv and directory comes from the ``remote_lane_start``
overlay it is constructed with. An action that misses a field it needs is refused naming it.
"""

from __future__ import annotations

from pathlib import Path

from omnibase_spi.contracts.services import (
    ModelLanePrepareWorktreeRequest,
    ModelLaneReadEngineExitRequest,
    ModelLaneReadLogTailRequest,
    ModelLaneStartEngineRequest,
    ModelLaneStopEngineRequest,
)
from omnibase_spi.protocols.lane import ProtocolLaneHostTransport

from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    EnumRemoteLaneStartAction,
    EnumRemoteLaneStartOutcome,
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    ModelRemoteLaneStartEffectOverlay,
)

_ACTION_FIELDS: dict[EnumRemoteLaneStartAction, tuple[str, ...]] = {
    EnumRemoteLaneStartAction.PREPARE_WORKTREE: ("host", "repo", "owner", "sha"),
    EnumRemoteLaneStartAction.START_ENGINE: ("host", "workdir", "model", "brief_path"),
    EnumRemoteLaneStartAction.READ_ENGINE_EXIT: ("host",),
    EnumRemoteLaneStartAction.STOP_ENGINE: ("host",),
    EnumRemoteLaneStartAction.READ_LOG_TAIL: ("host",),
    EnumRemoteLaneStartAction.WRITE_RECEIPT: ("receipt_json",),
}


class LaneHostOperations:
    """Prepare a worktree, start and stop an engine, read its exit and log, write the receipt."""

    def __init__(
        self,
        transport: ProtocolLaneHostTransport,
        overlay: ModelRemoteLaneStartEffectOverlay,
    ) -> None:
        self._transport = transport
        self._overlay = overlay

    def handle(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        missing = [
            name
            for name in _ACTION_FIELDS[request.action]
            if getattr(request, name) is None
        ]
        if missing:
            return self._refused(
                request, f"{request.action.value} needs {', '.join(missing)}"
            )
        match request.action:
            case EnumRemoteLaneStartAction.PREPARE_WORKTREE:
                return self._prepare(request)
            case EnumRemoteLaneStartAction.START_ENGINE:
                return self._start(request)
            case EnumRemoteLaneStartAction.READ_ENGINE_EXIT:
                return self._read_exit(request)
            case EnumRemoteLaneStartAction.STOP_ENGINE:
                return self._stop(request)
            case EnumRemoteLaneStartAction.READ_LOG_TAIL:
                return self._read_log(request)
            case EnumRemoteLaneStartAction.WRITE_RECEIPT:
                return self._write_receipt(request)

    @staticmethod
    def _refused(
        request: ModelRemoteLaneStartRequest, error: str
    ) -> ModelRemoteLaneStartResult:
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=EnumRemoteLaneStartOutcome.REFUSED,
            error=error,
        )

    def _prepare(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        assert request.host
        assert request.repo
        assert request.owner
        assert request.sha
        answer = self._transport.prepare_worktree(
            ModelLanePrepareWorktreeRequest(
                host=request.host,
                lane=request.lane,
                run_id=request.run_id,
                repo=request.repo,
                owner=request.owner,
                sha=request.sha,
                registry_root_candidates=self._overlay.home_candidates,
                timeout_seconds=self._overlay.prepare_timeout_seconds,
            )
        )
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=(
                EnumRemoteLaneStartOutcome.OK
                if answer.prepared
                else EnumRemoteLaneStartOutcome.FAILED
            ),
            registry_root=answer.registry_root,
            workdir=answer.workdir,
            error=answer.error,
        )

    def _start(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        assert request.host
        assert request.workdir
        assert request.model
        assert request.brief_path
        values = {
            "model": request.model,
            "brief_path": request.brief_path,
            "workdir": request.workdir,
        }
        answer = self._transport.start_engine_detached(
            ModelLaneStartEngineRequest(
                host=request.host,
                lane=request.lane,
                run_id=request.run_id,
                workdir=request.workdir,
                engine_argv=tuple(
                    part.format(**values) for part in self._overlay.engine_argv
                ),
                timeout_seconds=self._overlay.start_timeout_seconds,
            )
        )
        outcome = {
            "started": EnumRemoteLaneStartOutcome.OK,
            "failed": EnumRemoteLaneStartOutcome.FAILED,
            "unresolved": EnumRemoteLaneStartOutcome.UNRESOLVED,
        }[answer.state]
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=outcome,
            session_id=answer.session_id,
            error=answer.error,
        )

    def _read_exit(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        assert request.host
        answer = self._transport.read_engine_exit(
            ModelLaneReadEngineExitRequest(host=request.host, run_id=request.run_id)
        )
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=EnumRemoteLaneStartOutcome.OK,
            running=answer.running,
            exit_code=answer.exit_code,
        )

    def _stop(self, request: ModelRemoteLaneStartRequest) -> ModelRemoteLaneStartResult:
        assert request.host
        answer = self._transport.stop_engine(
            ModelLaneStopEngineRequest(
                host=request.host,
                run_id=request.run_id,
                grace_seconds=self._overlay.stop_grace_seconds,
            )
        )
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=(
                EnumRemoteLaneStartOutcome.OK
                if answer.confirmed
                else EnumRemoteLaneStartOutcome.FAILED
            ),
            confirmed=answer.confirmed,
            exit_code=answer.exit_code,
            error=None if answer.confirmed else answer.detail or "engine still running",
        )

    def _read_log(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        assert request.host
        answer = self._transport.read_log_tail(
            ModelLaneReadLogTailRequest(
                host=request.host, run_id=request.run_id, offset=request.offset
            )
        )
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=EnumRemoteLaneStartOutcome.OK,
            lines=answer.lines,
            next_offset=answer.next_offset,
        )

    def _write_receipt(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        assert request.receipt_json is not None
        path = Path(self._overlay.receipt_dir) / request.lane / f"{request.run_id}.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(request.receipt_json, encoding="utf-8")
        except OSError as exc:
            return ModelRemoteLaneStartResult(
                action=request.action,
                outcome=EnumRemoteLaneStartOutcome.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
        return ModelRemoteLaneStartResult(
            action=request.action,
            outcome=EnumRemoteLaneStartOutcome.OK,
            receipt_path=str(path),
        )
