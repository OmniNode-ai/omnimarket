# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only store access, the position file and acknowledged Kafka publication."""

import asyncio
import os
import sqlite3
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_cursor import (
    ModelHermesCursor,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_message import (
    ModelHermesMessage,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_captured import (
    ModelHermesTurnCaptured,
)
from omnimarket.topic_namespace import apply_topic_namespace


class SqliteHermesStore:
    """Open the agent's store read-only for each query; a missing store raises."""

    def __init__(self, *, busy_timeout_seconds: float) -> None:
        self._busy_timeout_seconds = busy_timeout_seconds

    @contextmanager
    def _open(self, store_path: str) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            f"{Path(store_path).resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=self._busy_timeout_seconds,
        )
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    def changed_sessions(
        self, store_path: str, after_id: int
    ) -> tuple[tuple[str, ...], int]:
        with self._open(store_path) as db:
            rows = db.execute(
                "SELECT session_id, MAX(id) AS last_id FROM messages "
                "WHERE id > ? GROUP BY session_id",
                (after_id,),
            ).fetchall()
        return (
            tuple(str(row["session_id"]) for row in rows),
            max((int(row["last_id"]) for row in rows), default=after_id),
        )

    def messages(
        self, store_path: str, session_id: str, after_id: int
    ) -> tuple[ModelHermesMessage, ...]:
        with self._open(store_path) as db:
            rows = db.execute(
                "SELECT id, role, content, tool_call_id, tool_calls, tool_name, "
                "timestamp FROM messages WHERE session_id = ? AND id > ? ORDER BY id",
                (session_id, after_id),
            ).fetchall()
        return tuple(ModelHermesMessage(**dict(row)) for row in rows)

    def model_of(self, store_path: str, session_id: str) -> str:
        with self._open(store_path) as db:
            row = db.execute(
                "SELECT model FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return str(row["model"] or "") if row else ""


class FileCursorStore:
    """Replace the position file atomically so a crash leaves a whole one."""

    def load(self, state_path: str) -> ModelHermesCursor:
        path = Path(state_path)
        if not path.exists():
            return ModelHermesCursor()
        return ModelHermesCursor.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, state_path: str, cursor: ModelHermesCursor) -> None:
        path = Path(state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f"{path.name}.tmp")
        staged.write_text(cursor.model_dump_json(), encoding="utf-8")
        os.replace(staged, path)


class KafkaTurnPublisher:
    """One producer for the run, opened on the first turn; each send is awaited."""

    def __init__(self, bus_lane: str | None = None) -> None:
        self._bus_lane = bus_lane
        self._runner: asyncio.Runner | None = None
        self._producer: Any = None
        self._binding: AbstractContextManager[Any] = nullcontext()

    def publish(self, topic: str, key: str, event: ModelHermesTurnCaptured) -> None:
        if self._runner is None:
            self._open()
        assert self._runner is not None
        self._runner.run(
            self._producer.send_and_wait(
                apply_topic_namespace(topic),
                event.model_dump_json().encode("utf-8"),
                key=key.encode("utf-8"),
            )
        )

    def _open(self) -> None:
        if self._bus_lane:
            # A named bus lane resolves its broker and the host's own client
            # identity the way the onex CLI does, never from this environment.
            from omnibase_infra.cli.delegate_lane_credentials import (
                resolve_lane_binding,
            )
            from omnibase_infra.event_bus.lane_client_transport_binding import (
                bind_lane_client_transport,
            )

            selection, transport = resolve_lane_binding(self._bus_lane)
            brokers = selection.bootstrap_servers
            if transport is not None:
                self._binding = bind_lane_client_transport(transport)
        else:
            brokers = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "").strip()
            if not brokers:
                raise RuntimeError("KAFKA_BOOTSTRAP_SERVERS must be configured")
        self._binding.__enter__()
        self._runner = asyncio.Runner()
        self._runner.run(self._start(brokers))

    async def _start(self, brokers: str) -> None:
        from aiokafka import AIOKafkaProducer
        from omnibase_infra.event_bus.kafka_auth import (
            build_aiokafka_auth_kwargs_for,
        )

        auth = build_aiokafka_auth_kwargs_for(brokers)
        security_protocol = str(auth.pop("security_protocol", "PLAINTEXT"))
        self._producer = AIOKafkaProducer(
            bootstrap_servers=brokers, security_protocol=security_protocol, **auth
        )
        await self._producer.start()

    def close(self) -> None:
        if self._runner is None:
            return
        try:
            self._runner.run(self._producer.stop())
        finally:
            self._runner.close()
            self._runner = None
            self._binding.__exit__(None, None, None)
