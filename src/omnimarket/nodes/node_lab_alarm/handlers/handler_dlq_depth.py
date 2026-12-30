# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dlq-depth condition: records arrived in a dead-letter topic (OMN-24939).

The reading and the bound are the infrastructure package's dead-letter monitor, run over a transport that reads the
lane's broker with the lane's own login. This handler turns the monitor's histogram into an alarm: one subject per
topic over its bound. A topic set that was not read in full, or holds no dead-letter topic, is INDETERMINATE, never OK.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib import resources
from types import TracebackType
from typing import Any

import yaml
from omnibase_infra.nodes.node_dlq_depth_evaluate_compute.models.enum_dlq_depth_verdict import (
    EnumDlqDepthVerdict,
)
from omnibase_infra.nodes.node_dlq_depth_monitor_effect.models.model_dlq_depth_monitor_request import (
    ModelDlqDepthMonitorRequest,
)
from omnibase_infra.nodes.node_dlq_depth_monitor_effect.models.model_dlq_depth_monitor_result import (
    ModelDlqDepthMonitorResult,
)
from omnibase_infra.protocols.protocol_dlq_admin_transport import TopicPartition
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_dlq_depth import (
    EnumDlqDepthOutcome,
    ModelDlqDepthCommand,
    ModelDlqDepthResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelAlarmBackend
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolDlqDepthMonitor,
    ProtocolDlqDepthTransport,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "dlq_depth"

_EXIT: dict[EnumDlqDepthOutcome, int] = {
    EnumDlqDepthOutcome.OK: 0,
    EnumDlqDepthOutcome.ALARM: 2,
    EnumDlqDepthOutcome.INDETERMINATE: 3,
}


class ModelDlqDepthBounds(BaseModel):
    """The contract's ``dlq_depth_bounds`` block; the code holds no default of its own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_seconds: int = Field(ge=60)
    max_arrivals_per_window: int = Field(ge=0)
    request_timeout_ms: int = Field(gt=0)
    #: The bound on one whole read; a broker slower than this is not read.
    timeout_seconds: float = Field(gt=0)


def load_bounds() -> ModelDlqDepthBounds:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelDlqDepthBounds.model_validate(contract["dlq_depth_bounds"])


def load_topics() -> dict[str, str]:
    """Topics by role from the node's contract."""
    return dict(yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["topics"])


class InMemoryDlqTransport:
    """Recorded topics: ``(retained, arrivals in the window)``, or None for a topic that answers no partition."""

    def __init__(
        self,
        topics: Mapping[str, tuple[int, int] | None],
        *,
        error: Exception | None = None,
    ) -> None:
        self.topics = dict(topics)
        self.error = error

    async def __aenter__(self) -> InMemoryDlqTransport:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None

    async def list_topics(self) -> Sequence[str]:
        if self.error is not None:
            raise self.error
        return sorted(self.topics)

    async def partitions_for_topic(self, topic: str) -> Sequence[int]:
        return [] if self.topics[topic] is None else [0]

    def _reading(self, topic: str) -> tuple[int, int]:
        return self.topics[topic] or (0, 0)

    async def beginning_offsets(
        self, partitions: Sequence[TopicPartition]
    ) -> Mapping[TopicPartition, int]:
        return dict.fromkeys(partitions, 0)

    async def end_offsets(
        self, partitions: Sequence[TopicPartition]
    ) -> Mapping[TopicPartition, int]:
        return {p: self._reading(p[0])[0] for p in partitions}

    async def offsets_for_times(
        self, partition_timestamps: Mapping[TopicPartition, int]
    ) -> Mapping[TopicPartition, int | None]:
        found: dict[TopicPartition, int | None] = {}
        for partition in partition_timestamps:
            retained, arrived = self._reading(partition[0])
            found[partition] = retained - arrived if arrived else None
        return found


class LaneDlqTransport:
    """Offsets of the lane's broker, read without a group: nothing is joined and nothing is committed."""

    def __init__(self, client_kwargs: Callable[[], dict[str, Any]]) -> None:
        self.client_kwargs = client_kwargs
        self._consumer: Any = None

    async def __aenter__(self) -> LaneDlqTransport:
        from aiokafka import AIOKafkaConsumer

        kwargs = self.client_kwargs()
        security_protocol = kwargs.pop("security_protocol", "PLAINTEXT")
        self._consumer = AIOKafkaConsumer(  # no-contract-check: offsets read for the lane's own broker; port boundary behind ProtocolDlqDepthTransport
            client_id="dlq-depth-alarm-consumer",
            group_id=None,
            enable_auto_commit=False,
            security_protocol=security_protocol,
            **kwargs,
        )
        await self._consumer.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._consumer.stop()

    async def list_topics(self) -> Sequence[str]:
        return sorted(await self._consumer.topics())

    async def partitions_for_topic(self, topic: str) -> Sequence[int]:
        # A consumer that subscribes to nothing holds no partition list: one offset read of the topic makes the
        # client fetch its metadata, after which it names every partition.
        if self._consumer.partitions_for_topic(topic) is None:
            await self._consumer.end_offsets(self._wire([(topic, 0)]))
        return sorted(self._consumer.partitions_for_topic(topic) or ())

    async def beginning_offsets(
        self, partitions: Sequence[TopicPartition]
    ) -> Mapping[TopicPartition, int]:
        raw = await self._consumer.beginning_offsets(self._wire(partitions))
        return {(tp.topic, tp.partition): offset for tp, offset in raw.items()}

    async def end_offsets(
        self, partitions: Sequence[TopicPartition]
    ) -> Mapping[TopicPartition, int]:
        raw = await self._consumer.end_offsets(self._wire(partitions))
        return {(tp.topic, tp.partition): offset for tp, offset in raw.items()}

    async def offsets_for_times(
        self, partition_timestamps: Mapping[TopicPartition, int]
    ) -> Mapping[TopicPartition, int | None]:
        wire = dict(
            zip(
                self._wire(list(partition_timestamps)),
                partition_timestamps.values(),
                strict=True,
            )
        )
        raw = await self._consumer.offsets_for_times(wire)
        return {
            (tp.topic, tp.partition): None if found is None else found.offset
            for tp, found in raw.items()
        }

    @staticmethod
    def _wire(partitions: Sequence[TopicPartition]) -> list[Any]:
        from aiokafka.structs import TopicPartition as WirePartition

        return [WirePartition(topic, partition) for topic, partition in partitions]


def _inmemory_transport(
    bus: ModelAlarmBackend,
    lane_kwargs: Callable[[str, int], dict[str, Any]],
) -> InMemoryDlqTransport:
    return InMemoryDlqTransport({})


def _lane_login_transport(
    bus: ModelAlarmBackend,
    lane_kwargs: Callable[[str, int], dict[str, Any]],
) -> LaneDlqTransport:
    timeout_ms = load_bounds().request_timeout_ms
    return LaneDlqTransport(lambda: lane_kwargs(bus.lane, timeout_ms))


def _declared_address_transport(
    bus: ModelAlarmBackend,
    lane_kwargs: Callable[[str, int], dict[str, Any]],
) -> LaneDlqTransport:
    timeout_ms = load_bounds().request_timeout_ms
    return LaneDlqTransport(
        lambda: {
            "bootstrap_servers": bus.bootstrap_servers,
            "request_timeout_ms": timeout_ms,
        }
    )


_TRANSPORT_BUILDERS: dict[
    str,
    Callable[
        [ModelAlarmBackend, Callable[[str, int], dict[str, Any]]],
        InMemoryDlqTransport | LaneDlqTransport,
    ],
] = {
    "inmemory": _inmemory_transport,
    "runtime": _lane_login_transport,
    "runtime_admin": _declared_address_transport,
}


def dlq_transport_for(
    bus: ModelAlarmBackend,
    lane_kwargs: Callable[[str, int], dict[str, Any]],
) -> InMemoryDlqTransport | LaneDlqTransport:
    """The transport of the overlay's backend: the lane's login, one declared address, or an empty fixture."""
    return _TRANSPORT_BUILDERS[bus.backend](bus, lane_kwargs)


class HandlerDlqDepth:
    """Run the dead-letter monitor and deliver an alarm for every topic over its bound."""

    def __init__(
        self,
        *,
        monitor: ProtocolDlqDepthMonitor,
        transport: ProtocolDlqDepthTransport,
        bounds: ModelDlqDepthBounds,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._monitor = monitor
        self._transport = transport
        self._bounds = bounds
        self._delivery = delivery

    async def _read(self) -> ModelDlqDepthMonitorResult:
        request = ModelDlqDepthMonitorRequest(
            correlation_id=uuid.uuid4(),
            window_seconds=self._bounds.window_seconds,
            default_max_arrivals_per_window=self._bounds.max_arrivals_per_window,
        )
        async with asyncio.timeout(self._bounds.timeout_seconds):
            async with self._transport:
                return await self._monitor.handle(request)

    def handle(self, request: ModelDlqDepthCommand) -> ModelDlqDepthResult:
        breaches: dict[str, str] = {}
        unread = ""
        evidence = "nothing read"
        read = 0
        try:
            monitored = asyncio.run(self._read())
        except Exception as exc:  # classify by type, never echo str(exc)
            unread = f"unreadable:{type(exc).__name__}"
        else:
            evaluation = monitored.evaluation
            read = evaluation.topics_observed
            for verdict in evaluation.verdicts:
                if verdict.verdict is not EnumDlqDepthVerdict.OK:
                    breaches[verdict.topic] = (
                        f"{verdict.arrivals_in_window} record(s) in {verdict.window_seconds}s "
                        f"(bound {verdict.max_arrivals_per_window}), {verdict.retained_depth} retained"
                    )
            if not monitored.topics_matched:
                unread = "no-dead-letter-topic"
            elif read < monitored.topics_matched:
                unread = "unreadable:partial"
            evidence = (
                f"{read} of {monitored.topics_matched} dead-letter topic(s) read, "
                f"{evaluation.total_arrivals_in_window} arrival(s) in {monitored.window_seconds}s"
            )
        if unread:
            evidence += f"; {unread}"
        if breaches:
            outcome = EnumDlqDepthOutcome.ALARM
            reasons = tuple(breaches)
            failure = f"alarm:{CONDITION}" + "".join(f";{t}" for t in reasons)
        elif unread:
            outcome = EnumDlqDepthOutcome.INDETERMINATE
            reasons = (unread,)
            failure = f"indeterminate:{unread}"
        else:
            outcome = EnumDlqDepthOutcome.OK
            reasons = ()
            failure = ""
        result = ModelDlqDepthResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{t}: {detail}" for t, detail in breaches.items()),
            reasons=reasons,
            evidence=evidence,
            topics_read=read,
            failure=failure,
        )
        if self._delivery is None or not request.write:
            return result
        return self._deliver(self._delivery, result, breaches)

    @staticmethod
    def _deliver(
        delivery: ProtocolAlarmDelivery,
        result: ModelDlqDepthResult,
        breaches: Mapping[str, str],
    ) -> ModelDlqDepthResult:
        """Hand the verdict to the alarm delivery. Only an OK ends an episode."""
        entries: tuple[str, ...] = ()
        failed = ""
        try:
            reply = delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=result.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(
                        ModelLabAlarm(condition=CONDITION, subject=t, detail=detail)
                        for t, detail in breaches.items()
                    ),
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            failed = f"delivery-unavailable:{type(exc).__name__}"
        else:
            entries = tuple(d.line() for d in reply.deliveries)
            if reply.outcome is EnumDeliveryOutcome.FAILED:
                failed = f"delivery-failed:{reply.failure}"
        failure = "; ".join(part for part in (result.failure, failed) if part)
        return result.model_copy(update={"delivery": entries, "failure": failure})


def run_tick(verb: str, handler: HandlerDlqDepth, out: Callable[[str], object]) -> int:
    """One dlq-depth tick: the run's events and lines, and its exit code."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDlqDepthCommand(
            correlation_id=f"lab-alarm-dlq-depth-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    topics = load_topics()
    final = (
        "dlq_depth_run_completed"
        if result.outcome is EnumDlqDepthOutcome.OK
        else "dlq_depth_run_failed"
    )
    for role in ("dlq_depth_run_started", final):
        out(f"EVENT topic={topics[role]} correlation_id={result.correlation_id}\n")
    out(
        f"DLQ-DEPTH outcome={result.outcome.value} topics_read={result.topics_read} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _EXIT[EnumDlqDepthOutcome.ALARM]
    return _EXIT[result.outcome]


__all__ = [
    "CONDITION",
    "HandlerDlqDepth",
    "InMemoryDlqTransport",
    "LaneDlqTransport",
    "ModelDlqDepthBounds",
    "dlq_transport_for",
    "load_bounds",
    "load_topics",
    "run_tick",
]
