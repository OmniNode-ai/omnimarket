# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure value-coercion helpers for the delegation projection writer."""

from __future__ import annotations

import json
import math
from decimal import Decimal
from typing import Any

from omnimarket.nodes.node_event_emit_effect.redaction import scrub_text

#: The ``delegation_events`` columns that hold a run's own text.
_STORED_TEXT_COLUMNS: tuple[str, ...] = ("prompt_text", "response_text")


def _redact_stored_text(row: dict[str, object]) -> dict[str, object]:
    """The row with each secret span in its prompt and response replaced.

    OMN-20481. The text is kept at its full length; only what the capture
    redaction contract's secret patterns match is replaced by its marker.
    """
    redacted = dict(row)
    for column in _STORED_TEXT_COLUMNS:
        value = redacted.get(column)
        if isinstance(value, str) and value:
            redacted[column] = scrub_text(value)[0]
    return redacted


def _safe_numeric_str(value: Any) -> str | None:
    if value is None:
        return None
    try:
        n = float(value)
        if not math.isfinite(n):
            return None
        return str(n)
    except (ValueError, TypeError):
        return None


def _safe_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        n = float(value)
        if not math.isfinite(n):
            return None
        return round(n)
    except (ValueError, TypeError):
        return None


def _coerce_gate_labels(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        return _coerce_gate_labels(decoded)
    if isinstance(value, list | tuple | set):
        return [str(item) for item in value if str(item)]
    return [str(value)]


def _gate_count(value: list[str] | None) -> int:
    return len(value or [])


def _as_decimal_local(value: object) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return Decimal(int(value))
    if isinstance(value, int | float):
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value)
        except (ValueError, ArithmeticError):
            return Decimal("0")
    return Decimal("0")


def _as_int_local(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float | Decimal):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0
