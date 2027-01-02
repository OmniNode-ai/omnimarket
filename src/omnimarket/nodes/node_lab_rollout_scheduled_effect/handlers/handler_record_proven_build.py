# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Record the build a namespace runs as proven, when it was applied outside the scheduled roll (OMN-28156).

The scheduled roll records the tag it rolled to once its check passes. An update applied by hand writes nothing, so a
namespace that follows this one keeps the older record. This records the named tag only when every workload the roll
reads runs it, every Deployment the roll waits on is ready, the registry lists it and the roll's own check passes. It
applies nothing and rolls nothing back.

A request can name holds (OMN-28116): a runtime-image container that stays on another build, with a reason and an end.
The record carries them, and a hold that has ended refuses it. A held Deployment still has to be Ready.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelProvenBuild,
    ModelRecordProvenBuildRequest,
    ModelRecordProvenBuildResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_proven_build import (
    ModelProvenBuildHold,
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
            refusal = self._refusal(request.tag, request.holds)
            if refusal is None:
                self._proven.write(
                    ModelProvenBuild(
                        namespace=self._namespace,
                        tag=request.tag,
                        proven_at=self._clock(),
                        holds=request.holds,
                    )
                )
        except Exception as exc:
            refusal = f"a step could not run: {type(exc).__name__}: {exc}"
        held = ", ".join(
            f"{hold.workload} until {hold.until.isoformat()} ({hold.reason})"
            for hold in request.holds
        )
        recorded = f"recorded {request.tag} as proven" + (
            f"; held: {held}" if held else ""
        )
        return ModelRecordProvenBuildResult(
            namespace=self._namespace,
            tag=request.tag,
            recorded=refusal is None,
            detail=refusal or recorded,
        )

    def _refusal(self, tag: str, holds: tuple[ModelProvenBuildHold, ...]) -> str | None:
        """Why the tag is not recorded, or ``None``; the running build is read again after the check."""
        if build_time(tag) is None:
            return f"{tag} is not a build tag"
        held = self._proven.read()
        if held is not None and held.namespace != self._namespace:
            return f"the record there belongs to {held.namespace}"
        if tag not in self._registry.read_tags():
            return f"the registry does not list {tag}"
        before = self._not_running(tag, holds)
        if before is not None:
            return before
        check = self._check.check(self._namespace)
        if not (check.signin_ok and check.answer_ok):
            return (
                f"check failed: signin_ok={check.signin_ok} answer_ok={check.answer_ok}"
                + (f"; detail: {check.detail}" if check.detail else "")
            )
        return self._not_running(tag, holds)

    def _not_running(
        self, tag: str, holds: tuple[ModelProvenBuildHold, ...]
    ) -> str | None:
        now = self._clock()
        for hold in holds:
            if hold.until <= now:
                return f"the hold on {hold.workload} ended at {hold.until.isoformat()}"
        images = self._workloads.read_images(self._namespace)
        if holds and not any(image.tag == tag for image in images):
            return f"{tag} is not the build running: no declared container runs it"
        other = Counter(
            (image.image, image.tag) for image in images if image.tag != tag
        )
        behind = (
            [
                c
                for c in self._workloads.read_runtime_containers(self._namespace)
                if c.tag != tag
            ]
            if other
            else []
        )
        named = {f"{c.name}/{c.container}" for c in behind}
        for hold in holds:
            if hold.workload not in named:
                return f"the hold on {hold.workload} names no runtime container behind {tag}"
        held = {hold.workload for hold in holds}
        other -= Counter(
            (c.image, c.tag) for c in behind if f"{c.name}/{c.container}" in held
        )
        if other:
            unheld = [
                name for c in behind if (name := f"{c.name}/{c.container}") not in held
            ]
            also = ", ".join(sorted({t for _, t in other}))
            listed = f" ({', '.join(unheld[:5])})" if unheld else ""
            return f"{tag} is not the build running: also running {also}{listed}"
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
