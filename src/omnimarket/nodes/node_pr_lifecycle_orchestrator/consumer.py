# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Kafka consumer for node_pr_lifecycle_orchestrator.

Subscribes to ``onex.cmd.omnimarket.pr-lifecycle-orchestrator-start.v1`` and
runs the merge sweep workflow. On completion emits
``onex.evt.omnimarket.pr-lifecycle-orchestrator-completed.v1``.

Environment:
    KAFKA_BOOTSTRAP_SERVERS   Redpanda/Kafka bootstrap (required)
    KAFKA_BROKER              Alias for KAFKA_BOOTSTRAP_SERVERS (fallback)
    PR_LIFECYCLE_GROUP        Consumer group ID
                              (default: local.omnimarket.pr-lifecycle-orchestrator.consume.v1)

Usage:
    python -m omnimarket.nodes.node_pr_lifecycle_orchestrator.consumer
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.kafka_auth import build_aiokafka_auth_kwargs_from_env

from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
    TOPIC_PR_LIFECYCLE_COMPLETED,
    TOPIC_PR_LIFECYCLE_FAILED,
    TOPIC_PR_LIFECYCLE_START,
    ModelPrLifecycleStartCommand,
)
from omnimarket.topic_namespace import apply_topic_namespace

logger = logging.getLogger(__name__)

_DEFAULT_GROUP = "local.omnimarket.pr-lifecycle-orchestrator.consume.v1"

# The fields of the orchestrator's result that the completed event carries.
_COMPLETED_RESULT_FIELDS = {
    "prs_inventoried",
    "prs_merged",
    "prs_not_confirmed",
    "conclusions",
    "prs_fixed",
    "prs_skipped",
    "final_state",
    "error_message",
}


def _trace_id(raw: Any) -> str:
    """The id a refusal carries, read before anything is validated."""
    outer = raw if isinstance(raw, dict) else {}
    inner = outer.get("payload")
    found = inner.get("correlation_id") if isinstance(inner, dict) else None
    return str(found or outer.get("correlation_id") or uuid4())


def _parse_command(
    raw: Any, trace_id: str | None = None
) -> ModelPrLifecycleStartCommand:
    body, outer_id = raw, None
    if isinstance(raw, dict) and "payload" in raw:
        # The envelope forbids unknown keys: no choice may stand beside the payload.
        envelope = ModelEventEnvelope[object].model_validate(raw)
        body, outer_id = envelope.payload, envelope.correlation_id
    # A body that is not an object has no keys to read and is refused here.
    command = ModelPrLifecycleStartCommand.model_validate(
        {
            **body,
            "correlation_id": (
                trace := body.get("correlation_id") or trace_id or _trace_id(raw)
            ),
            "run_id": re.sub(
                r"[^A-Za-z0-9._-]",
                "-",
                str(
                    body.get("run_id")
                    or f"{datetime.now(tz=UTC):%Y%m%d-%H%M%S}-{str(trace)[:6]}"
                ),
            )[:128],
        }
    )
    if outer_id not in (None, command.correlation_id):
        raise ValueError("the envelope's tracing id differs from the command's")
    return command


async def _invoke_pr_lifecycle(command: ModelPrLifecycleStartCommand) -> dict[str, Any]:
    """Wire and run the PR lifecycle orchestrator. Returns a completion payload."""
    from typing import cast

    from omnibase_core.protocols.event_bus.protocol_event_bus_publisher import (
        ProtocolEventBusPublisher,
    )

    from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
        HandlerPrLifecycleOrchestrator,
    )
    from omnimarket.nodes.node_pr_lifecycle_orchestrator.plugin import (
        bind_run_ports,
    )

    bus, container = await bind_run_ports()
    result = await HandlerPrLifecycleOrchestrator(
        event_bus=cast(ProtocolEventBusPublisher, bus), container=container
    ).handle(command)

    return {
        **result.model_dump(mode="json", include=_COMPLETED_RESULT_FIELDS),
        "correlation_id": str(command.correlation_id),
        "run_id": command.run_id,
        "completed_at": datetime.now(tz=UTC).isoformat(),
    }


def _build_failure_payload(cmd: dict[str, Any], exc: Exception) -> dict[str, Any]:
    return {
        "correlation_id": str(cmd.get("correlation_id", "")),
        "run_id": str(cmd.get("run_id", "")),
        "phase": "pr_lifecycle",
        "error": str(exc),
        "failed_at": datetime.now(tz=UTC).isoformat(),
    }


async def _run_consumer(broker: str, group_id: str) -> None:
    try:
        from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
    except ImportError:
        logger.error("aiokafka is not installed. Install with: uv add aiokafka")
        sys.exit(1)

    consumer = AIOKafkaConsumer(
        apply_topic_namespace(TOPIC_PR_LIFECYCLE_START),
        bootstrap_servers=broker,
        group_id=group_id,
        auto_offset_reset="latest",
        enable_auto_commit=False,
        **build_aiokafka_auth_kwargs_from_env(),
    )
    producer = AIOKafkaProducer(
        bootstrap_servers=broker,
        value_serializer=lambda v: json.dumps(v, default=str).encode("utf-8"),
        **build_aiokafka_auth_kwargs_from_env(),
    )

    await consumer.start()
    await producer.start()
    logger.info(
        "pr-lifecycle consumer started — broker=%s group=%s topic=%s",
        broker,
        group_id,
        TOPIC_PR_LIFECYCLE_START,
    )

    stop_event = asyncio.Event()

    def _handle_signal(sig: int, _: Any) -> None:
        logger.info("received signal %s, shutting down", sig)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _handle_signal)

    try:
        async for msg in consumer:
            if stop_event.is_set():
                break
            trace, command = str(uuid4()), None
            try:
                raw = json.loads(msg.value.decode("utf-8"))
                trace = _trace_id(raw)
                command = _parse_command(raw, trace)
                logger.info(
                    "received pr-lifecycle-start command correlation_id=%s "
                    "run_id=%s dry_run=%s",
                    command.correlation_id,
                    command.run_id,
                    command.dry_run,
                )
                payload = await _invoke_pr_lifecycle(command)
                await producer.send_and_wait(
                    apply_topic_namespace(TOPIC_PR_LIFECYCLE_COMPLETED), payload
                )
                await consumer.commit()
                logger.info(
                    "pr-lifecycle-completed emitted correlation_id=%s "
                    "prs_merged=%d prs_fixed=%d final_state=%s",
                    command.correlation_id,
                    payload["prs_merged"],
                    payload["prs_fixed"],
                    payload["final_state"],
                )
            except Exception as exc:
                failure = _build_failure_payload(
                    {
                        "correlation_id": trace,
                        "run_id": command.run_id if command else "",
                    },
                    exc,
                )
                await producer.send_and_wait(
                    apply_topic_namespace(TOPIC_PR_LIFECYCLE_FAILED), failure
                )
                await consumer.commit()
                logger.error(
                    "pr-lifecycle failed correlation_id=%s: %s",
                    trace,
                    exc,
                    exc_info=True,
                )
    finally:
        await consumer.stop()
        await producer.stop()
        logger.info("pr-lifecycle consumer stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    broker = os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or os.environ.get(
        "KAFKA_BROKER", ""
    )
    group_id = os.environ.get("PR_LIFECYCLE_GROUP", _DEFAULT_GROUP)
    asyncio.run(_run_consumer(broker, group_id))


if __name__ == "__main__":
    main()
