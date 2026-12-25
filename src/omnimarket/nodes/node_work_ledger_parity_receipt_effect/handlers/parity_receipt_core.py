# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure decisions of the daily parity receipt writer (OMN-23251, from OMN-20536).

The skip rule: a day is owed a receipt when the ledger holds none for it, or when the newest receipt for it shows
``missing`` or ``unexplained`` above 0 (or does not show them at all, which proves nothing). A day whose newest
receipt shows both at 0 is skipped. Newest is the latest timestamp cell, and the later line on a tie.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal

from omnimarket.nodes.node_work_ledger_parity_receipt_effect.models.model_parity_receipt import (
    ModelParityReceiptSettings,
)

Owed = Literal["no-receipt", "newest-unhealthy", "newest-clean"]


@dataclass(frozen=True)
class ReceiptRow:
    stamp: str
    day: str
    missing: int | None
    unexplained: int | None
    position: int

    @property
    def clean(self) -> bool:
        return self.missing == 0 and self.unexplained == 0


def row_pattern(lane: str) -> re.Pattern[str]:
    """One receipt line of the lane: the timestamp, the lane cell and the day cell."""
    return re.compile(
        r"^(?P<stamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| STATUS \| lane="
        + re.escape(lane)
        + r" \| .*\| day=(?P<day>\d{4}-\d{2}-\d{2}) \|"
    )


def _count(line: str, cell: str) -> int | None:
    found = re.search(rf"\| {cell}=(\d+) \|", line)
    return int(found.group(1)) if found else None


def receipt_rows(text: str, lane: str) -> list[ReceiptRow]:
    pattern = row_pattern(lane)
    rows: list[ReceiptRow] = []
    for position, line in enumerate(text.splitlines()):
        found = pattern.match(line)
        if found is None:
            continue
        rows.append(
            ReceiptRow(
                stamp=found.group("stamp"),
                day=found.group("day"),
                missing=_count(line, "missing"),
                unexplained=_count(line, "unexplained"),
                position=position,
            )
        )
    return rows


def newest_receipt(text: str, lane: str, day: str) -> ReceiptRow | None:
    rows = [row for row in receipt_rows(text, lane) if row.day == day]
    return max(rows, key=lambda row: (row.stamp, row.position), default=None)


def receipt_owed(text: str, lane: str, day: str) -> Owed:
    newest = newest_receipt(text, lane, day)
    if newest is None:
        return "no-receipt"
    return "newest-clean" if newest.clean else "newest-unhealthy"


def newest_verb_cell(text: str, lane: str, day: str) -> str | None:
    """The ``verb_diff`` cell of the day's newest parity receipt (``not-run`` when it has none); None without a receipt."""
    newest = newest_receipt(text, lane, day)
    if newest is None:
        return None
    found = re.search(r"\| verb_diff=([^ |]+) \|", text.splitlines()[newest.position])
    return found.group(1) if found else "not-run"


def receipt_day(now: datetime, settings: ModelParityReceiptSettings) -> str | None:
    """The UTC day a run at ``now`` owes a receipt for, or None before the not-before time."""
    now = now.astimezone(UTC)
    if now.time() < time(settings.not_before_hour, settings.not_before_minute):
        return None
    return (now.date() - timedelta(days=1)).isoformat()


class ParitySettingAbsentError(KeyError):
    """A setting the projection login needs is absent from the settings store; the message names its store key."""

    def __str__(self) -> str:
        return str(self.args[0])


def _required(
    document: Mapping[str, str], key: str, settings: ModelParityReceiptSettings
) -> str:
    value = document.get(key, "").strip()
    if not value:
        raise ParitySettingAbsentError(
            f"settings store key {settings.dsn_overlay_id}/{key} is absent"
        )
    return value


def build_dsn(
    document: Mapping[str, str],
    fetch_secret: Callable[[str], str],
    port: int,
    settings: ModelParityReceiptSettings,
) -> str:
    """The projection DSN from the settings store's document; the password is fetched by its reference only here.

    Raises ParitySettingAbsentError naming the store key when a setting is absent; the secret is not fetched then."""
    host = _required(document, settings.dsn_host_key, settings).rsplit("@", 1)[-1]
    user = _required(document, settings.dsn_user_key, settings)
    database = _required(document, settings.dsn_database_key, settings)
    reference = _required(document, settings.dsn_password_ref_key, settings)
    password = fetch_secret(reference)
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"
