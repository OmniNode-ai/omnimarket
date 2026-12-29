# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the source record out of one quarantine record.

Three shapes reach the quarantine topic (omnibase_infra): a parsed dead letter
(``original_topic`` and ``original_payload``), an unparseable one (the bytes,
base64) and a projection failure envelope (``source_topic`` and the decoded
``original_message``).
"""

from __future__ import annotations

import base64
import json
from typing import Any, NamedTuple

from omnimarket.projection.envelope import (
    strip_runner_injected_keys,
    unwrap_envelope,
)


class SourceRecord(NamedTuple):
    topic: str
    data: dict[str, Any]
    partition: int
    offset: int


def read_source_record(value: bytes) -> SourceRecord:
    """The record that was refused. Raises ``ValueError`` naming why not."""
    body = json.loads(value)
    if not isinstance(body, dict):
        raise ValueError("the record is not a JSON object")
    if body.get("quarantine_class") == "unparseable_dlq_record":
        encoded = body.get("original_raw_value_b64")
        if not isinstance(encoded, str):
            raise ValueError("unparseable record with no bytes")
        return read_source_record(base64.b64decode(encoded, validate=True))
    if body.get("quarantine_class") == "parsed_dlq_record":
        letter = body.get("original_payload")
        if not isinstance(letter, dict):
            raise ValueError("quarantined record with no original_payload")
        return _from_letter(str(body.get("original_topic") or ""), letter)
    return _from_letter("", body)


def _from_letter(topic: str, letter: dict[str, Any]) -> SourceRecord:
    if letter.get("redacted_fields"):
        raise ValueError("credential fields were removed; the body is incomplete")
    message = letter.get("original_message")
    if not isinstance(message, dict):
        raise ValueError("no original_message")
    source_topic = letter.get("source_topic")
    if source_topic:  # a projection envelope: the message is the decoded payload
        return SourceRecord(
            str(source_topic),
            strip_runner_injected_keys(
                {k: v for k, v in message.items() if k != "_db"}
            ),
            int(letter.get("source_partition") or 0),
            int(letter.get("source_offset") or 0),
        )
    topic = topic or str(letter.get("original_topic") or "")
    raw = message.get("value")
    if not topic or not isinstance(raw, str):
        raise ValueError("no source topic and value")
    data = unwrap_envelope(raw.encode("utf-8"))
    if data is None:
        # The topic is known, so a body that is not JSON counts against it.
        data = {}
    return SourceRecord(
        topic,
        strip_runner_injected_keys(data),
        int(message.get("partition") or 0),
        int(message.get("offset") or 0),
    )
