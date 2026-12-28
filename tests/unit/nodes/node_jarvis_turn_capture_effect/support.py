# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A traces.db built from the recorded OpenJarvis schema, written the way its TraceStore writes a turn."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

SCHEMA = Path(__file__).with_name("fixtures") / "openjarvis_traces_schema.sql"


def create_database(path: Path) -> Path:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.commit()
    connection.close()
    return path


def add_turn(
    path: Path,
    trace_id: str,
    *,
    query: str,
    result: str,
    model: str = "fixture-model",
    steps: tuple[tuple[str, Mapping[str, object], Mapping[str, object]], ...] = (),
) -> None:
    connection = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO traces (trace_id, query, agent, model, engine, result,"
        " started_at, ended_at) VALUES (?, ?, 'orchestrator', ?, 'ollama', ?, ?, ?)",
        (trace_id, query, model, result, 1_800_000_000.0, 1_800_000_002.0),
    )
    for index, (step_type, step_input, step_output) in enumerate(steps):
        connection.execute(
            "INSERT INTO trace_steps (trace_id, step_index, step_type, input, output)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                trace_id,
                index,
                step_type,
                json.dumps(step_input),
                json.dumps(step_output),
            ),
        )
    connection.commit()
    connection.close()


class RecordingPublisher:
    """Keeps every publish; refuses the event ids it is told to refuse."""

    def __init__(self) -> None:
        self.published: list[dict[str, object]] = []
        self.refuse_prompts: set[str] = set()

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
        if payload["prompt"] in self.refuse_prompts:
            return False
        self.published.append(
            {"topic": topic, "event_id": event_id, "payload": dict(payload)}
        )
        return True
