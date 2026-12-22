# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerContractSurface: where a node's contract says the lab can see it run, as a pure function (OMN-28118).

The probe in the lab treats a node as local when its contract declares no topic and no runtime profile, and as a
runtime node otherwise, and the judge then demands a runtime log mention. A runtime node that no topic feeds is
never logged by a runtime, so the lab refuses it only after a lab slot is spent. This reads the same contract before
that: a node is LOCAL (no topic, no profile), CONSUMED (it subscribes to a topic, so a runtime wires it and logs it),
DECLARED (its own ``lab_proof_surface`` block says how it runs outside the runtime and what proves it) or UNDETERMINED
(a profile or a publish topic with nothing consuming it, and no declaration), which is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
    SURFACE_KEY,
    ModelContractLabSurface,
    ModelContractSurfaceRequest,
    ModelContractSurfaceResult,
    ModelContractSurfaceVerdict,
)


def _empty(value: object) -> bool:
    return value is None or value in ([], {}, "")


def _profiles(document: Mapping[str, Any]) -> list[object]:
    profiles: list[object] = [document.get("runtime_profiles")]
    descriptor = document.get("descriptor")
    if descriptor is not None:
        profiles.append(
            descriptor.get("runtime_profiles")
            if isinstance(descriptor, Mapping)
            else "?"
        )
    return profiles


def _topics(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    bus = document.get("event_bus")
    if bus is None:
        return {}
    return bus if isinstance(bus, Mapping) else None


class HandlerContractSurface:
    """The contract-surface check: pure, no I/O, no clock."""

    def classify(
        self, node: str, document: Mapping[str, Any]
    ) -> ModelContractSurfaceVerdict:
        """Classify one node contract."""
        if SURFACE_KEY in document:
            try:
                ModelContractLabSurface.model_validate(document[SURFACE_KEY])
            except ValidationError as exc:
                return ModelContractSurfaceVerdict(
                    node=node,
                    kind=EnumSurfaceKind.UNDETERMINED,
                    detail=f"{SURFACE_KEY} does not read: {exc.error_count()} problem(s), first at "
                    f"{'.'.join(str(p) for p in exc.errors()[0]['loc'])}",
                )
            return ModelContractSurfaceVerdict(
                node=node,
                kind=EnumSurfaceKind.DECLARED,
                detail=f"{SURFACE_KEY} names how it runs and what proves it",
            )
        bus = _topics(document)
        if bus is None:
            return ModelContractSurfaceVerdict(
                node=node,
                kind=EnumSurfaceKind.UNDETERMINED,
                detail="event_bus is not a mapping, so the lab cannot tell where the node runs",
            )
        subscribes = bus.get("subscribe_topics")
        if not _empty(subscribes):
            return ModelContractSurfaceVerdict(
                node=node,
                kind=EnumSurfaceKind.CONSUMED,
                detail="subscribes to a topic, so a runtime wires and logs it",
            )
        no_topics = all(_empty(v) for k, v in bus.items() if k != "version")
        if no_topics and all(_empty(p) for p in _profiles(document)):
            return ModelContractSurfaceVerdict(
                node=node,
                kind=EnumSurfaceKind.LOCAL,
                detail="declares no topic and no runtime profile, so the lab skips it",
            )
        return ModelContractSurfaceVerdict(
            node=node,
            kind=EnumSurfaceKind.UNDETERMINED,
            detail=(
                "declares a runtime profile or a topic but subscribes to none, so no runtime consumes or logs it and the "
                f"lab proof would refuse it; add a {SURFACE_KEY} block (runs_by, reason, substitute_proof) saying where it "
                "runs and what proves it"
            ),
        )

    def handle(
        self, request: ModelContractSurfaceRequest
    ) -> ModelContractSurfaceResult:
        """Classify every contract; ``ok`` unless one is undetermined."""
        verdicts = tuple(
            self.classify(c.node, c.document)
            for c in sorted(request.contracts, key=lambda c: c.node)
        )
        return ModelContractSurfaceResult(
            ok=all(v.kind is not EnumSurfaceKind.UNDETERMINED for v in verdicts),
            verdicts=verdicts,
        )
