# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent_messages table's columns and its one INSERT: the first row for a record, and for a message, is kept."""

from __future__ import annotations

from typing import Final

AGENT_MESSAGE_COLUMNS: Final[tuple[str, ...]] = (
    "source_partition",
    "source_offset",
    "status",
    "refusal_reason",
    "refusal_detail",
    "from_agent",
    "to_agent",
    "thread",
    "kind",
    "message_id",
    "target_message_id",
    "platform",
    "text",
    "sent_at",
    "broker_at",
    "sender_verified",
    "projected_at",
)

_TABLE: Final[str] = "public.agent_messages"


def insert_statement() -> str:
    """INSERT ... ON CONFLICT DO NOTHING; RETURNING answers one row for a new message and none for a replay or a resend.

    No conflict target, so both keys apply: the record's partition and offset, and the sender and message id of a readable
    row (migration 0002).
    """
    columns = ", ".join(AGENT_MESSAGE_COLUMNS)
    placeholders = ", ".join(f"${i}" for i in range(1, len(AGENT_MESSAGE_COLUMNS) + 1))
    return (
        f"INSERT INTO {_TABLE} ({columns}) VALUES ({placeholders}) "
        "ON CONFLICT DO NOTHING RETURNING source_offset"
    )
