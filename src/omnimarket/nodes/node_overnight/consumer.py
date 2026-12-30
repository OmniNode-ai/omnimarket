# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Kafka consumer for node_overnight.

Subscribes to ``onex.cmd.omnimarket.overnight-start.v1`` and runs the
overnight session pipeline. On completion emits
``onex.evt.omnimarket.overnight-session-completed.v1``. On failure emits
``onex.evt.omnimarket.overnight-session-failed.v1`` with correlation_id
and error. A dry command gets neither event: its result, or its failure, is
written to the log only, and its read position is committed.

Environment:
    KAFKA_BOOTSTRAP_SERVERS   Redpanda/Kafka bootstrap (required)
    KAFKA_BROKER              Alias for KAFKA_BOOTSTRAP_SERVERS (fallback)
    OVERNIGHT_GROUP           Consumer group ID
                              (default: local.omnimarket.overnight.consume.1.0.0)

Usage:
    python -m omnimarket.nodes.node_overnight.consumer
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from omnibase_infra.event_bus.kafka_auth import build_aiokafka_auth_kwargs_from_env

from omnimarket.nodes.node_overnight.handlers.handler_overnight import (
    TOPIC_OVERNIGHT_COMPLETE as TOPIC_OVERNIGHT_COMPLETED,
)
from omnimarket.nodes.node_overnight.handlers.handler_overnight import (
    TOPIC_OVERNIGHT_FAILED,
    TOPIC_OVERNIGHT_START,
)
from omnimarket.topic_namespace import apply_topic_namespace

logger = logging.getLogger(__name__)

_DEFAULT_GROUP = "local.omnimarket.overnight.consume.1.0.0"
_CONTRACT_PATH = Path(__file__).with_name("contract.yaml")


class _SyncKafkaEventPublisher:
    """Synchronous adapter for HandlerOvernight's event publisher seam."""

    def __init__(self) -> None:
        from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

        self._bus = EventBusKafka.default()
        asyncio.run(self._bus.start())

    def __call__(self, topic: str, payload: bytes) -> None:
        asyncio.run(self._bus.publish(topic, key=None, value=payload))

    def close(self) -> None:
        asyncio.run(self._bus.close())


def _build_event_publisher() -> _SyncKafkaEventPublisher:
    return _SyncKafkaEventPublisher()


def _discard_event(topic: str, payload: bytes) -> None:
    """Publisher seam for a command that must publish nothing."""
    return


def _parse_command(raw: dict[str, Any]) -> dict[str, Any]:
    correlation_id = raw.get("correlation_id") or str(uuid4())
    max_cycles = int(raw.get("max_cycles", 0))
    skip_nightly_loop = bool(raw.get("skip_nightly_loop", False))
    skip_build_loop = bool(raw.get("skip_build_loop", False))
    skip_merge_sweep = bool(raw.get("skip_merge_sweep", False))
    dry_run = bool(raw.get("dry_run", False))
    enable_self_loop = bool(raw.get("enable_self_loop", True))
    loop_delay_seconds = int(raw.get("loop_delay_seconds", 300))
    return {
        "correlation_id": correlation_id,
        "max_cycles": max_cycles,
        "skip_nightly_loop": skip_nightly_loop,
        "skip_build_loop": skip_build_loop,
        "skip_merge_sweep": skip_merge_sweep,
        "dry_run": dry_run,
        "enable_self_loop": enable_self_loop,
        "loop_delay_seconds": loop_delay_seconds,
    }


def _invoke_overnight(cmd: dict[str, Any]) -> dict[str, Any]:
    from omnimarket.nodes.node_overnight.handlers.handler_overnight import (
        HandlerOvernight,
        ModelOvernightCommand,
    )

    command = ModelOvernightCommand(
        correlation_id=cmd["correlation_id"],
        max_cycles=cmd["max_cycles"],
        skip_nightly_loop=cmd["skip_nightly_loop"],
        skip_build_loop=cmd["skip_build_loop"],
        skip_merge_sweep=cmd["skip_merge_sweep"],
        dry_run=cmd["dry_run"],
        enable_self_loop=cmd["enable_self_loop"],
        loop_delay_seconds=cmd["loop_delay_seconds"],
    )

    # A dry command acts on nothing, so no publisher is built for it.
    event_publisher = None if command.dry_run else _build_event_publisher()
    handler_error: Exception | None = None
    try:
        handler = HandlerOvernight(
            event_bus=event_publisher or _discard_event,
            contract_path=_CONTRACT_PATH,
        )
        result = handler.handle(command, dispatch_phases=True)
    except Exception as exc:
        handler_error = exc
        raise
    finally:
        try:
            if event_publisher is not None:
                event_publisher.close()
        except Exception:
            if handler_error is None:
                raise

    return {
        "correlation_id": str(cmd["correlation_id"]),
        "session_status": result.session_status.value
        if hasattr(result.session_status, "value")
        else str(result.session_status),
        "phases_run": result.phases_run,
        "phases_failed": result.phases_failed,
        "completed_at": datetime.now(tz=UTC).isoformat(),
    }


def _build_failure_payload(correlation_id: str, exc: Exception) -> dict[str, Any]:
    return {
        "correlation_id": correlation_id,
        "phase": "overnight",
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
        apply_topic_namespace(TOPIC_OVERNIGHT_START),
        bootstrap_servers=broker,
        group_id=group_id,
        value_deserializer=lambda b: json.loads(b.decode("utf-8")),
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
        "overnight consumer started — broker=%s group=%s topic=%s",
        broker,
        group_id,
        TOPIC_OVERNIGHT_START,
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

            raw: dict[str, Any] = msg.value if isinstance(msg.value, dict) else {}
            cmd = _parse_command(raw)
            correlation_id = cmd["correlation_id"]
            logger.info(
                "received overnight-start command correlation_id=%s "
                "max_cycles=%d dry_run=%s",
                correlation_id,
                cmd["max_cycles"],
                cmd["dry_run"],
            )

            try:
                payload = await asyncio.to_thread(_invoke_overnight, cmd)
                if not cmd["dry_run"]:
                    await producer.send_and_wait(
                        apply_topic_namespace(TOPIC_OVERNIGHT_COMPLETED), payload
                    )
                await consumer.commit()
                if cmd["dry_run"]:
                    logger.info(
                        "dry run, overnight-session-completed not sent: %s", payload
                    )
                else:
                    logger.info(
                        "overnight-session-completed emitted correlation_id=%s "
                        "session_status=%s phases_run=%d phases_failed=%d",
                        correlation_id,
                        payload["session_status"],
                        len(payload["phases_run"]),
                        len(payload["phases_failed"]),
                    )
            except Exception as exc:
                failure = _build_failure_payload(correlation_id, exc)
                if cmd["dry_run"]:
                    logger.warning(
                        "dry run, overnight-session-failed not sent: %s", failure
                    )
                else:
                    await producer.send_and_wait(
                        apply_topic_namespace(TOPIC_OVERNIGHT_FAILED), failure
                    )
                await consumer.commit()
                logger.error(
                    "overnight failed correlation_id=%s: %s",
                    correlation_id,
                    exc,
                    exc_info=True,
                )
    finally:
        await consumer.stop()
        await producer.stop()
        logger.info("overnight consumer stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    broker = os.environ.get("KAFKA_BOOTSTRAP_SERVERS") or os.environ.get(
        "KAFKA_BROKER", ""
    )
    group_id = os.environ.get("OVERNIGHT_GROUP", _DEFAULT_GROUP)
    asyncio.run(_run_consumer(broker, group_id))


if __name__ == "__main__":
    main()
