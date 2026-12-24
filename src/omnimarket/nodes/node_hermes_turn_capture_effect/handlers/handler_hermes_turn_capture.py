# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish each finished turn once and keep the read position."""

from uuid import UUID

from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_capture import (
    ModelHermesTurnCaptureCommand,
    ModelHermesTurnCaptureResult,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.protocols import (
    ProtocolCursorStore,
    ProtocolHermesStore,
    ProtocolTurnPublisher,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.turn_assembly import (
    assemble_turns,
)


class HandlerHermesTurnCapture:
    """The position of a turn is saved only after its publication is acknowledged."""

    def __init__(
        self,
        *,
        store: ProtocolHermesStore,
        cursors: ProtocolCursorStore,
        publisher: ProtocolTurnPublisher,
        topic: str,
    ) -> None:
        self._store = store
        self._cursors = cursors
        self._publisher = publisher
        self._topic = topic

    def handle(
        self, request: ModelHermesTurnCaptureCommand
    ) -> ModelHermesTurnCaptureResult:
        cursor = self._cursors.load(request.state_path)
        changed, scanned_to = self._store.changed_sessions(
            request.store_path, cursor.scanned_to
        )
        positions = dict(cursor.sessions)
        open_sessions: list[str] = []
        event_ids: list[UUID] = []
        published = 0
        for session_id in sorted(set(changed) | set(cursor.open_sessions)):
            rows = self._store.messages(
                request.store_path, session_id, positions.get(session_id, 0)
            )
            turns = assemble_turns(
                rows,
                session_id=session_id,
                model=self._store.model_of(request.store_path, session_id),
                host=request.host,
            )
            done = 0
            for turn in turns:
                event_ids.append(turn.event_id)
                done = turn.last_message_id
                if request.dry_run:
                    continue
                self._publisher.publish(self._topic, session_id, turn)
                published += 1
                positions[session_id] = done
                self._cursors.save(
                    request.state_path,
                    cursor.model_copy(update={"sessions": dict(positions)}),
                )
            if any(row.role == "user" and row.id > done for row in rows):
                open_sessions.append(session_id)
        if not request.dry_run:
            self._cursors.save(
                request.state_path,
                cursor.model_copy(
                    update={
                        "scanned_to": scanned_to,
                        "sessions": positions,
                        "open_sessions": tuple(open_sessions),
                    }
                ),
            )
        return ModelHermesTurnCaptureResult(
            event_ids=tuple(event_ids),
            events_published=published,
            open_sessions=len(open_sessions),
        )
