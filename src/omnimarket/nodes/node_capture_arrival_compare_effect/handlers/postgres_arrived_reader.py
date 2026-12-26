# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only Postgres boundary: distinct events per host and source in one window.

It counts distinct event ids, so a resent event counts once. A tool call is its PreToolUse event and a prompt its UserPromptSubmit.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from importlib import resources

import yaml

from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelArrivedCount,
)

_QUERY = (
    "SELECT host, COALESCE(actor, 'unknown'), "
    "count(DISTINCT event_id) FILTER (WHERE hook_event_name = 'PreToolUse'), "
    "count(DISTINCT event_id) FILTER (WHERE hook_event_name = 'UserPromptSubmit') "
    "FROM omninode_internal.claude_hook_events "
    "WHERE emitted_at >= %s AND emitted_at < %s AND host IS NOT NULL "
    "AND hook_event_name IN ('PreToolUse', 'UserPromptSubmit') "
    "GROUP BY 1, 2"
)


class PostgresArrivedReader:
    def __init__(self, *, dsn: str) -> None:
        if not dsn.strip():
            raise RuntimeError("events table reads DSN is empty")
        self._dsn = dsn

    def read(self, start: datetime, end: datetime) -> Sequence[ModelArrivedCount]:
        from omnimarket.projection.postgres_read_database import connect_read_only

        connection = connect_read_only(self._dsn)
        try:
            with connection.cursor() as cursor:
                cursor.execute(_QUERY, (start, end))
                return tuple(
                    ModelArrivedCount(
                        host=row[0], source=row[1], tool_calls=row[2], prompts=row[3]
                    )
                    for row in cursor.fetchall()
                )
        finally:
            connection.close()


def reads_source_ref() -> str:
    """The secret reference of the events table address, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_capture_arrival_compare_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["reads_source"]["dsn_env"])


def open_arrived_reader() -> PostgresArrivedReader:
    """The reader on the address the secret store holds for the contract's reference; never guessed."""
    secret = resolve_api_key_loop_safe(reads_source_ref())
    return PostgresArrivedReader(dsn=secret.get_secret_value() if secret else "")
