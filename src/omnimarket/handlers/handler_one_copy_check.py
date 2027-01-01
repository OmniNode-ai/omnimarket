# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One behaviour, one live implementation; one resource, every writer under its lock (OMN-24558).

A fix can land in a copy no installed job calls while the copy that is run keeps the old behaviour, and a host
environment with several writers drifts when one of them takes no lock. This decides both over referrers already read:
a behaviour with two implementations referenced (``multiple_live``), none (``none_live``) or a referenced one that is not
where the fix landed (``fix_not_live``), and a writer that holds none of the resource's lock markers
(``writer_without_lock``). Only an installed unit or a tick makes an implementation live. Comment lines count for nothing.

Pure: no I/O, no clock, the same answer for any input order.
"""

from __future__ import annotations

from omnimarket.models.model_one_copy_check import (
    ModelBehaviour,
    ModelBehaviourReading,
    ModelLiveImplementation,
    ModelOneCopyCheckRequest,
    ModelOneCopyCheckResult,
    ModelOneCopyFinding,
    ModelReferrer,
    ModelResource,
    ModelResourceReading,
)

FINDING_MULTIPLE_LIVE = "multiple_live"
FINDING_NONE_LIVE = "none_live"
FINDING_FIX_NOT_LIVE = "fix_not_live"
FINDING_WRITER_WITHOUT_LOCK = "writer_without_lock"
_RUNNING_KINDS = frozenset({"unit", "tick"})


class HandlerOneCopyCheck:
    """``handle(request) -> result`` over referrers already read: no I/O and no clock."""

    def _code(self, referrer: ModelReferrer) -> str:
        """The referrer's text without its comment lines."""
        return "\n".join(
            line
            for line in referrer.text.splitlines()
            if not line.strip().startswith(referrer.comment_prefixes)
        )

    def _read_behaviour(
        self, behaviour: ModelBehaviour, running: list[ModelReferrer]
    ) -> tuple[ModelBehaviourReading, list[ModelOneCopyFinding]]:
        live: list[ModelLiveImplementation] = []
        unreferenced: list[str] = []
        for implementation in sorted(
            behaviour.implementations, key=lambda item: item.id
        ):
            referrers = sorted(
                referrer.id
                for referrer in running
                if any(
                    marker in self._code(referrer) for marker in implementation.markers
                )
            )
            if referrers:
                live.append(
                    ModelLiveImplementation(
                        id=implementation.id, referrers=tuple(referrers)
                    )
                )
            else:
                unreferenced.append(implementation.id)
        live_ids = [item.id for item in live]
        findings: list[ModelOneCopyFinding] = []
        if len(live) > 1:
            detail = "; ".join(
                f"{item.id} run by {', '.join(item.referrers)}" for item in live
            )
            findings.append(
                ModelOneCopyFinding(
                    code=FINDING_MULTIPLE_LIVE, subject=behaviour.name, detail=detail
                )
            )
        if not live:
            findings.append(
                ModelOneCopyFinding(
                    code=FINDING_NONE_LIVE,
                    subject=behaviour.name,
                    detail="no installed unit or tick references any implementation",
                )
            )
        if (
            behaviour.fix_landed_in is not None
            and behaviour.fix_landed_in not in live_ids
        ):
            findings.append(
                ModelOneCopyFinding(
                    code=FINDING_FIX_NOT_LIVE,
                    subject=behaviour.name,
                    detail=f"the fix landed in {behaviour.fix_landed_in}; live: {', '.join(live_ids) or 'none'}",
                )
            )
        reading = ModelBehaviourReading(
            name=behaviour.name,
            live=tuple(live),
            unreferenced=tuple(unreferenced),
            fix_landed_in=behaviour.fix_landed_in,
        )
        return reading, findings

    def _read_resource(
        self, resource: ModelResource, referrers: list[ModelReferrer]
    ) -> tuple[ModelResourceReading, list[ModelOneCopyFinding]]:
        writers = sorted(
            (
                referrer
                for referrer in referrers
                if any(
                    marker in self._code(referrer) for marker in resource.write_markers
                )
            ),
            key=lambda referrer: referrer.id,
        )
        unlocked = [
            referrer.id
            for referrer in writers
            if not any(
                marker in self._code(referrer) for marker in resource.lock_markers
            )
        ]
        findings = [
            ModelOneCopyFinding(
                code=FINDING_WRITER_WITHOUT_LOCK,
                subject=resource.name,
                detail=f"{referrer_id} writes the resource and takes none of its lock markers",
            )
            for referrer_id in unlocked
        ]
        reading = ModelResourceReading(
            name=resource.name,
            writers=tuple(referrer.id for referrer in writers),
            writers_without_lock=tuple(unlocked),
        )
        return reading, findings

    def handle(self, request: ModelOneCopyCheckRequest) -> ModelOneCopyCheckResult:
        """The verdict of the one-copy check over the referrers the request carries."""
        every = list(request.referrers)
        running = [referrer for referrer in every if referrer.kind in _RUNNING_KINDS]
        behaviours: list[ModelBehaviourReading] = []
        resources: list[ModelResourceReading] = []
        findings: list[ModelOneCopyFinding] = []
        for behaviour in sorted(request.behaviours, key=lambda item: item.name):
            reading, found = self._read_behaviour(behaviour, running)
            behaviours.append(reading)
            findings.extend(found)
        for resource in sorted(request.resources, key=lambda item: item.name):
            resource_reading, found = self._read_resource(resource, every)
            resources.append(resource_reading)
            findings.extend(found)
        return ModelOneCopyCheckResult(
            as_of=request.as_of,
            ok=not findings,
            behaviours=tuple(behaviours),
            resources=tuple(resources),
            findings=tuple(findings),
        )
