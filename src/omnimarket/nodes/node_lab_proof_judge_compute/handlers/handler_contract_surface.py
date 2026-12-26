# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerContractSurface: where a node's contract says the lab can see it run, as a pure function (OMN-28118).

The probe in the lab treats a node as local when its contract declares no topic and no runtime profile, and as a
runtime node otherwise, and the judge then demands a runtime log mention. A runtime node that no topic feeds is
never logged by a runtime, so the lab refuses it only after a lab slot is spent. This reads the same contract before
that: a node is LOCAL (no topic, no profile), CONSUMED (it subscribes to a topic, so a runtime wires it and logs it),
DECLARED (its own ``lab_proof_surface`` block says how it runs outside the runtime and what proves it) or UNDETERMINED
(a profile or a publish topic with nothing consuming it, and no declaration), which is refused.

A node that passes that is then UNCALLED, and refused, when a command topic it subscribes to is named by no publisher,
schedule, unit or workflow step outside it, unless its contract declares a start that holds (OMN-28363) or its
``caller_owed`` block names the ticket criterion that will add the caller. The caller of this handler gathers the
named topics and reads the declared start; a topic it did not report has no caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.models.model_node_trigger import ModelNodeStartReading
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
    CALLER_OWED_KEY,
    SURFACE_KEY,
    ModelCallerOwed,
    ModelContractLabSurface,
    ModelContractSurfaceRequest,
    ModelContractSurfaceResult,
    ModelContractSurfaceVerdict,
    ModelNodeContractDocument,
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


def _declared_problems(node: str, start: ModelNodeStartReading) -> str:
    """Why each declared start earns nothing; empty when the contract declares none."""
    problems = list(start.problems)
    if start.invalid_fields:
        problems.append(
            f"runtime_dispatch declares a trigger with an invalid field: {start.invalid_fields}"
        )
    if start.unnamed_command is not None:
        problems.append(f"on_demand command does not name {node}")
    return "; ".join(problems)


def _block_to_add(node: str) -> str:
    """The declaration to paste. The path is a placeholder, so it holds only once a real file is named."""
    return (
        "runtime_dispatch:\n"
        "  callers:\n"
        f"    # a file of this repository, outside {node} and tests/, that starts it\n"
        f'    - path: "<file that names {node}>"\n'
    )


def command_topics(document: Mapping[str, Any]) -> tuple[str, ...]:
    """The command topics a node contract subscribes to."""
    bus = _topics(document)
    subscribes = bus.get("subscribe_topics") if bus else None
    if not isinstance(subscribes, list):
        return ()
    return tuple(t for t in subscribes if isinstance(t, str) and ".cmd." in t)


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

    def _verdict(
        self, contract: ModelNodeContractDocument
    ) -> ModelContractSurfaceVerdict:
        """The surface verdict, then the caller check over the node's command topics."""
        node, document = contract.node, contract.document
        surface = self.classify(node, document)
        if surface.kind is EnumSurfaceKind.UNDETERMINED:
            return surface
        if CALLER_OWED_KEY in document:
            try:
                ModelCallerOwed.model_validate(document[CALLER_OWED_KEY])
            except ValidationError as exc:
                return ModelContractSurfaceVerdict(
                    node=node,
                    kind=EnumSurfaceKind.UNCALLED,
                    detail=f"{CALLER_OWED_KEY} does not read: {exc.error_count()} problem(s); it names a ticket "
                    "(OMN-n) and a criterion (ACn)",
                )
            return surface
        uncalled = [
            t for t in command_topics(document) if t not in contract.named_topics
        ]
        if not uncalled or contract.start.holds:
            return surface
        refused = (
            f"no publisher, schedule, unit or workflow step names {', '.join(uncalled)}"
        )
        problems = _declared_problems(node, contract.start)
        if problems:
            detail = f"{refused}, and the declared start does not hold: {problems}"
        else:
            detail = (
                f"{refused}; add the caller, or declare {CALLER_OWED_KEY} (ticket, criterion) naming the ticket "
                "criterion that will add it, or declare what starts the node: runtime_dispatch.host_unit, "
                f"runtime_dispatch.on_demand (a command that names {node}, and its owner) or this block, merged "
                f"into contract.yaml:\n{_block_to_add(node)}"
            )
        return ModelContractSurfaceVerdict(
            node=node, kind=EnumSurfaceKind.UNCALLED, detail=detail
        )

    def handle(
        self, request: ModelContractSurfaceRequest
    ) -> ModelContractSurfaceResult:
        """Judge every contract; ``ok`` unless one is undetermined or uncalled."""
        verdicts = tuple(
            self._verdict(c) for c in sorted(request.contracts, key=lambda c: c.node)
        )
        return ModelContractSurfaceResult(
            ok=all(
                v.kind not in (EnumSurfaceKind.UNDETERMINED, EnumSurfaceKind.UNCALLED)
                for v in verdicts
            ),
            verdicts=verdicts,
        )
