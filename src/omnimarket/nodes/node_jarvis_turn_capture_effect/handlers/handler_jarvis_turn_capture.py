# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Effect handler: publish each new turn of an OpenJarvis traces database once (OMN-28252).

The topic and the defaults are the contract's, handed to the constructor. The database is opened read-only. The position
file names the last turn the broker acknowledged and is rewritten after each one.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.models.agent_turn.model_agent_turn_captured import (
    ModelAgentTurnCaptured,
    ModelAgentTurnToolCall,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.models import (
    EnumJarvisTurnCaptureStatus,
    ModelJarvisTurnCaptureRequest,
    ModelJarvisTurnCaptureResult,
    ModelJarvisTurnCaptureSettings,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.protocols import (
    ProtocolAgentTurnPublisher,
)

EVENT_TYPE = "agent.turn_captured"
AGENT_PLATFORM = "openjarvis"


def turn_event_id(trace_id: str) -> str:
    """Stable across runs, so a turn sent again keeps one id."""
    return hashlib.sha256(f"openjarvis-turn:{trace_id}".encode()).hexdigest()


def _as_text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _timestamp(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value else None


def _tool_calls(
    connection: sqlite3.Connection, trace_id: str
) -> tuple[ModelAgentTurnToolCall, ...]:
    """The calls that ran; when the store records none, the calls the model asked for."""
    ran: list[ModelAgentTurnToolCall] = []
    asked: list[ModelAgentTurnToolCall] = []
    for step_type, step_input, step_output in connection.execute(
        "SELECT step_type, input, output FROM trace_steps"
        " WHERE trace_id = ? ORDER BY step_index, id",
        (trace_id,),
    ):
        given, produced = json.loads(step_input), json.loads(step_output)
        if step_type == "tool_call":
            result = produced.get("result")
            ran.append(
                ModelAgentTurnToolCall(
                    name=str(given.get("tool", "")),
                    arguments=_as_text(given.get("arguments", {})),
                    result=None if result is None else _as_text(result),
                    success=produced.get("success"),
                )
            )
        elif step_type == "generate":
            for call in produced.get("tool_calls") or []:
                function: Mapping[str, object] = call.get("function") or call
                asked.append(
                    ModelAgentTurnToolCall(
                        name=str(function.get("name", "")),
                        arguments=_as_text(function.get("arguments", {})),
                    )
                )
    return tuple(ran or asked)


def _read_position(path: Path) -> tuple[int, str]:
    """(row id, trace id) of the last acknowledged turn; a missing file is the start."""
    if not path.exists():
        return 0, ""
    stored = json.loads(path.read_text(encoding="utf-8"))
    return int(stored["row_id"]), str(stored["trace_id"])


def _write_position(path: Path, row_id: int, trace_id: str) -> None:
    held = path.with_name(path.name + ".tmp")
    with held.open("w", encoding="utf-8") as handle:
        json.dump({"row_id": row_id, "trace_id": trace_id}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    held.replace(path)


@contextmanager
def _one_pass_at_a_time(position: Path) -> Iterator[None]:
    """Two overlapping passes would both send the same turns."""
    position.parent.mkdir(parents=True, exist_ok=True)
    with position.with_name(position.name + ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class HandlerJarvisTurnCapture:
    """Publish the turns added to the traces database since the kept position."""

    def __init__(
        self,
        *,
        publisher: ProtocolAgentTurnPublisher,
        settings: ModelJarvisTurnCaptureSettings,
    ) -> None:
        self._publisher = publisher
        self._settings = settings

    def handle(
        self, request: ModelJarvisTurnCaptureRequest
    ) -> ModelJarvisTurnCaptureResult:
        database = Path(
            request.database_path or self._settings.database_path
        ).expanduser()
        position = Path(
            request.position_path or self._settings.position_path
        ).expanduser()
        limit = request.max_turns or self._settings.max_turns_per_run
        sent: list[tuple[str, str]] = []
        status, detail = EnumJarvisTurnCaptureStatus.OK, ""
        with _one_pass_at_a_time(position):
            try:
                row_id, trace_id = _read_position(position)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return ModelJarvisTurnCaptureResult(
                    status=EnumJarvisTurnCaptureStatus.POSITION_UNREADABLE,
                    detail=f"{position.name}: {type(exc).__name__}",
                )
            try:
                with closing(connect_existing_for_read(database)) as connection:
                    for turn_row, turn in self._new_turns(
                        connection, row_id, trace_id, limit
                    ):
                        event_id = turn_event_id(turn.turn_id)
                        if not self._publisher.publish(
                            topic=self._settings.topic,
                            event_type=EVENT_TYPE,
                            payload=turn.model_dump(mode="json"),
                            event_id=event_id,
                            partition_key=AGENT_PLATFORM,
                        ):
                            status = EnumJarvisTurnCaptureStatus.PUBLISH_REFUSED
                            detail = f"the publish of turn {turn.turn_id} was refused"
                            break
                        _write_position(position, turn_row, turn.turn_id)
                        sent.append((turn.turn_id, event_id))
            except (sqlite3.Error, ValueError) as exc:
                status = EnumJarvisTurnCaptureStatus.DATABASE_UNREADABLE
                detail = f"{database.name}: {type(exc).__name__}: {exc}"
        return ModelJarvisTurnCaptureResult(
            status=status,
            published=len(sent),
            turn_ids=tuple(turn_id for turn_id, _ in sent),
            event_ids=tuple(event_id for _, event_id in sent),
            detail=detail,
        )

    def _new_turns(
        self, connection: sqlite3.Connection, row_id: int, trace_id: str, limit: int
    ) -> Iterator[tuple[int, ModelAgentTurnCaptured]]:
        if row_id:
            held = connection.execute(
                "SELECT trace_id FROM traces WHERE id = ?", (row_id,)
            ).fetchone()
            if held is None or held[0] != trace_id:
                row_id = 0  # the database was recreated; its ids start again
        rows = connection.execute(
            "SELECT id, trace_id, query, result, agent, model, engine, started_at,"
            " ended_at FROM traces WHERE id > ? ORDER BY id LIMIT ?",
            (row_id, limit),
        ).fetchall()
        for row in rows:
            yield (
                row[0],
                ModelAgentTurnCaptured(
                    agent_platform=AGENT_PLATFORM,
                    turn_id=row[1],
                    prompt=row[2],
                    reply=row[3],
                    agent=row[4],
                    model=row[5],
                    engine=row[6],
                    started_at=_timestamp(row[7]),
                    ended_at=_timestamp(row[8]),
                    tool_calls=_tool_calls(connection, row[1]),
                ),
            )


__all__: list[str] = [
    "AGENT_PLATFORM",
    "EVENT_TYPE",
    "HandlerJarvisTurnCapture",
    "turn_event_id",
]
