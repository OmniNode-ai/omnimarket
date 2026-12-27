# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Number a deployed delegation run's steps from its terminal.

OMN-19972 wrote this for the client's runtime port, which numbers a run after the
terminal comes back. OMN-27474 moved it here unchanged so the delegation
orchestrator numbers a gateway run's steps from the same terminal with the same
code: one run, one way of numbering it, whichever side publishes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from omnimarket.nodes.node_delegate_skill_orchestrator.run_step_recorder import (
    RunStepRecorder,
)

__all__ = [
    "BufferedRunStepPublisher",
    "BufferedStep",
    "bus_attempts",
    "flatten_terminal_payload",
    "record_bus_run",
    "text_or_none",
]


class BufferedStep:
    __slots__ = ("event_id", "event_type", "partition_key", "payload", "topic")

    def __init__(
        self,
        *,
        topic: str,
        event_type: str,
        payload: dict[str, object],
        event_id: str,
        partition_key: str | None,
    ) -> None:
        self.topic = topic
        self.event_type = event_type
        self.payload = payload
        self.event_id = event_id
        self.partition_key = partition_key


class BufferedRunStepPublisher:
    """Holds the recorder's steps, in its order, until the port awaits the bus."""

    def __init__(self) -> None:
        self.pending: list[BufferedStep] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.pending.append(
            BufferedStep(
                topic=topic,
                event_type=event_type,
                payload=dict(payload),
                event_id=event_id,
                partition_key=partition_key,
            )
        )
        return True


def text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def bus_attempts(
    flat: Mapping[str, object], *, status: str
) -> list[Mapping[str, object]]:
    """The chain's attempts, from its escalation ladder or, failing that, the terminal."""
    history = flat.get("escalation_history")
    if isinstance(history, list | tuple):
        ladder = [entry for entry in history if isinstance(entry, Mapping)]
        if ladder:
            return ladder
    cause = flat.get("routed_failure_cause")
    provider_failed = isinstance(cause, Mapping) and cause.get("kind") == "provider"
    failure = text_or_none(flat.get("terminal_failure_reason")) or text_or_none(
        flat.get("failure_reason")
    )
    attempt: dict[str, object] = {
        "backend_ref": flat.get("backend_ref") or flat.get("route"),
        "model_used": flat.get("model_used"),
        "tier": flat.get("cost_tier_name"),
        "latency_ms": flat.get("latency_ms"),
    }
    if status == "completed":
        attempt["acceptance_decision"] = "accept"
    elif provider_failed:
        attempt["acceptance_decision"] = "terminate"
        attempt["acceptance_reason"] = "provider_call_failed"
        attempt["failure_reasons"] = [failure] if failure else []
    else:
        attempt["acceptance_decision"] = "terminate"
        attempt["acceptance_reason"] = (
            text_or_none(cause.get("kind")) if isinstance(cause, Mapping) else None
        ) or "quality_gate_rejection"
        attempt["failure_reasons"] = [failure] if failure else []
    return [attempt]


def record_bus_run(
    recorder: RunStepRecorder,
    *,
    task_type: str,
    status: str,
    flat: Mapping[str, object] | None,
    started_at: datetime,
    candidates: Sequence[str] = (),
) -> None:
    """Take a deployed run's steps in the order the chain took them.

    ``candidates`` are the models the run's route chose from, in the route's
    order (OMN-27474 AC39); the terminal does not carry them, so the caller that
    holds the route passes them. None given records none.
    """
    recorder.request(task_type=task_type)
    if flat is None:
        recorder.terminal(succeeded=False, failure_cause=status)
        return
    model = text_or_none(flat.get("model_used"))
    backend = text_or_none(flat.get("backend_ref")) or text_or_none(flat.get("route"))
    if backend is None and flat.get("routing_disposition") == "unrouted":
        recorder.terminal(
            succeeded=False,
            model_id=model,
            failure_cause=text_or_none(flat.get("unrouted_reason")) or "unrouted",
        )
        return
    tier = text_or_none(flat.get("cost_tier_name")) or "unknown"
    attempts = bus_attempts(flat, status=status)
    for index, attempt in enumerate(attempts):
        attempt_backend = (
            text_or_none(attempt.get("backend_ref")) or backend or "unknown"
        )
        attempt_model = text_or_none(attempt.get("model_used")) or model
        recorder.routing(
            backend_id=attempt_backend,
            model_id=attempt_model or "",
            tier=text_or_none(attempt.get("tier")) or tier,
            candidates=candidates,
        )
        last = index == len(attempts) - 1
        latency = attempt.get("latency_ms")
        if last and not isinstance(latency, int):
            latency = flat.get("latency_ms")
        reason_code = text_or_none(attempt.get("acceptance_reason"))
        reasons = attempt.get("failure_reasons")
        detail = (
            "; ".join(str(r) for r in reasons)
            if isinstance(reasons, list | tuple) and reasons
            else None
        )
        provider_failed = reason_code == "provider_call_failed"
        recorder.provider_call(
            started_at=started_at,
            duration_ms=latency if isinstance(latency, int) and latency >= 0 else None,
            backend_id=attempt_backend,
            model_id=attempt_model,
            failure_cause=reason_code if provider_failed else None,
            reason=detail if provider_failed else None,
        )
        if provider_failed:
            continue
        accepted = attempt.get("acceptance_decision") == "accept"
        recorder.quality_gate(
            backend_id=attempt_backend,
            failure_cause=None if accepted else (reason_code or "rejected"),
            reason=None if accepted else detail,
        )
    recorder.terminal(
        succeeded=status == "completed", backend_id=backend, model_id=model
    )


def flatten_terminal_payload(payload: dict[str, object]) -> dict[str, object]:
    # OMN-14600: retained for the legacy double-nested wire shape (a bespoke
    # inner envelope carrying its own "topic" + "payload" keys). The runtime
    # now publishes a SINGLE canonical envelope whose payload is the
    # unwrapped ModelDelegationResult directly, which has no "payload" key of
    # its own — the isinstance check below is False and this is a no-op
    # pass-through for that (current) shape.
    nested_payload = payload.get("payload")
    if isinstance(nested_payload, dict):
        flattened = dict(nested_payload)
        topic = payload.get("topic")
        if isinstance(topic, str) and topic:
            flattened["terminal_topic"] = topic
        payload = flattened
    if "routing_disposition" not in payload:
        return payload
    # V2 carries the routed backend identity and the producer's manifest version.
    # Its quality evaluation is nested; expose the same facts to the receipt.
    flattened = dict(payload)
    flattened["provider"] = payload.get("backend_ref") or ""
    flattened["pricing_manifest_version"] = payload.get("pricing_manifest_version", 0)
    evaluation = payload.get("quality_bar_evaluation")
    if isinstance(evaluation, dict):
        flattened.update(evaluation)
    failure = payload.get("terminal_failure_reason")
    if isinstance(failure, str):
        flattened["failure_reason"] = failure
    return flattened
