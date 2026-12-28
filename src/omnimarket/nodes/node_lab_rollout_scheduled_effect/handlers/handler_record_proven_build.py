# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Record the build a namespace runs as proven, when it was applied outside the scheduled roll (OMN-28156).

The scheduled roll records the tag it rolled to once its check passes. An update applied by hand writes nothing, so a
namespace that follows this one keeps the older record. This records the named tag only when every workload the roll
reads runs it, every Deployment the roll waits on is ready, the registry lists it and the roll's own check passes. It
applies nothing and rolls nothing back.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelProvenBuild,
    ModelRecordProvenBuildRequest,
    ModelRecordProvenBuildResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    ProtocolProvenBuild,
    ProtocolRegistryTagReader,
    ProtocolRolloutCheck,
    ProtocolWorkloadReader,
)


class HandlerRecordProvenBuild:
    """Check the running build the way a roll does, then record its tag."""

    def __init__(
        self,
        *,
        namespace: str,
        registry: ProtocolRegistryTagReader,
        workloads: ProtocolWorkloadReader,
        check: ProtocolRolloutCheck,
        proven: ProtocolProvenBuild,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._namespace = namespace
        self._registry = registry
        self._workloads = workloads
        self._check = check
        self._proven = proven
        self._clock = clock

    def handle(
        self, request: ModelRecordProvenBuildRequest
    ) -> ModelRecordProvenBuildResult:
        try:
            refusal = self._refusal(request.tag)
            if refusal is None:
                self._proven.write(
                    ModelProvenBuild(
                        namespace=self._namespace,
                        tag=request.tag,
                        proven_at=self._clock(),
                    )
                )
        except Exception as exc:
            refusal = f"a step could not run: {type(exc).__name__}: {exc}"
        return ModelRecordProvenBuildResult(
            namespace=self._namespace,
            tag=request.tag,
            recorded=refusal is None,
            detail=refusal or f"recorded {request.tag} as proven",
        )

    def _refusal(self, tag: str) -> str | None:
        """Why the tag is not recorded, or ``None``; the running build is read again after the check."""
        if build_time(tag) is None:
            return f"{tag} is not a build tag"
        held = self._proven.read()
        if held is not None and held.namespace != self._namespace:
            return f"the record there belongs to {held.namespace}"
        if tag not in self._registry.read_tags():
            return f"the registry does not list {tag}"
        before = self._not_running(tag)
        if before is not None:
            return before
        check = self._check.check(self._namespace)
        if not (check.signin_ok and check.answer_ok):
            return (
                f"check failed: signin_ok={check.signin_ok} answer_ok={check.answer_ok}"
                + (f"; detail: {check.detail}" if check.detail else "")
            )
        return self._not_running(tag)

    def _not_running(self, tag: str) -> str | None:
        images = self._workloads.read_images(self._namespace)
        other = sorted({image.tag for image in images if image.tag != tag})
        if other:
            behind = [
                f"{held.name}/{held.container}"
                for held in self._workloads.read_runtime_containers(self._namespace)
                if held.tag != tag
            ]
            named = f" ({', '.join(behind[:5])})" if behind else ""
            return f"{tag} is not the build running: also running {', '.join(other)}{named}"
        unready = next(
            (
                d
                for d in self._workloads.read_readiness(self._namespace)
                if not d.is_ready
            ),
            None,
        )
        if unready is not None:
            return f"Deployment {unready.name} is not Ready ({unready.reason})"
        return None


__all__: list[str] = ["HandlerRecordProvenBuild"]
