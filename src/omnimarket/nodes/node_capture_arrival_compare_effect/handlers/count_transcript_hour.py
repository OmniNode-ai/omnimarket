# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count what one host's Claude Code transcripts hold for one hour (pure; the caller reads the files).

A tool call is one tool_use block, counted once per id however often its record repeats. A prompt is a user record with text that is
not meta, not a compaction summary and not a tool result.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelSourceCount,
)

SOURCE = "claude"


def _records(texts: Iterable[str]) -> Iterable[dict[str, Any]]:
    for text in texts:
        for line in text.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and isinstance(record.get("message"), dict):
                yield record


def count_transcript_hour(
    texts: Iterable[str], start: datetime, end: datetime
) -> ModelSourceCount:
    tool_ids: set[str] = set()
    prompt_ids: set[str] = set()
    for record in _records(texts):
        stamp = record.get("timestamp")
        if not isinstance(stamp, str):
            continue
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if not start <= at < end:
            continue
        content = record["message"].get("content")
        blocks = (
            [b for b in content if isinstance(b, dict)]
            if isinstance(content, list)
            else []
        )
        if record.get("type") == "assistant":
            tool_ids.update(
                str(b.get("id")) for b in blocks if b.get("type") == "tool_use"
            )
        elif record.get("type") == "user":
            if record.get("isMeta") is True or record.get("isCompactSummary") is True:
                continue
            if any(b.get("type") == "tool_result" for b in blocks):
                continue
            if isinstance(content, str) or any(b.get("type") == "text" for b in blocks):
                prompt_ids.add(str(record.get("uuid") or f"{stamp}:{content}"))
    return ModelSourceCount(
        source=SOURCE, tool_calls=len(tool_ids), prompts=len(prompt_ids)
    )
