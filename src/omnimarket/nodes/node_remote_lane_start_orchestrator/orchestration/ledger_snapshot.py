# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger snapshot a lane start stages on its host (OMN-23528, OMN-28261).

A gzip tar with one member, named as the ledger, holding rows from the work-ledger reader: every row of the
last ``snapshot_recent_window`` (contract ``timeouts``) and the durable rows (claims, closes, rulings, consents, holds) of the last
``MAX_WINDOW_HOURS``. No ledger file is opened; a reader that does not answer is a ``LedgerSnapshotError``.
The member is mode 0o444 with the mtime of the injected clock, and the base64 of the tar is what the ssh
transport's ``stage_ledger_snapshot`` carries in the request's ``content`` and unpacks on the host.
"""

from __future__ import annotations

import base64
import io
import re
import tarfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.ledger_rows_unreadable_error import (
    LedgerRowsUnreadableError,
)
from omnimarket.handlers.ledger_rows_via_node import (
    MAX_WINDOW_HOURS,
    read_ledger_rows_range_via_node,
)
from omnimarket.handlers.node_timeouts_reader import load_node_timeouts

_FROZEN = ConfigDict(frozen=True, extra="forbid")

#: A plain ledger file name: starts with a letter or digit, plain characters, and ends ``.md``; a path
#: separator or any other shape is refused.
_LEDGER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.md")


DURABLE_KINDS = ("CLAIM", "TERMINAL", "RULING", "OPERATOR-CONSENT", "HOLD", "RELEASE")


class LedgerSnapshotError(ValueError):
    """The snapshot cannot be made: the name is not a plain ledger name, or a read of the ledger or a roll failed."""


class ModelLedgerSnapshot(BaseModel):
    """The staged snapshot: the base64 gzip tar and what it holds."""

    model_config = _FROZEN

    content: str
    ledger: str
    ledger_bytes: int
    archive_files: int
    tar_bytes: int


def build_ledger_snapshot(
    ledger: Path,
    *,
    now: Callable[[], float] = time.time,
    rows_reader: Callable[..., tuple[str, ...]] | None = None,
) -> ModelLedgerSnapshot:
    """The work-ledger rows as one read-only gzip tar; ``ledger`` only names the member.

    Raises ``LedgerSnapshotError`` when the name is not a plain ledger name or the reader does not answer.
    """
    name = ledger.name
    if not _LEDGER_NAME_RE.fullmatch(name):
        raise LedgerSnapshotError(
            f"ledger {ledger}: name {name!r} is not a plain ledger file name matching {_LEDGER_NAME_RE.pattern}"
        )
    rows_reader = rows_reader or read_ledger_rows_range_via_node
    moment = datetime.fromtimestamp(now(), UTC)
    try:
        durable = rows_reader(
            "lane-start-snapshot",
            moment - timedelta(hours=MAX_WINDOW_HOURS),
            kinds=DURABLE_KINDS,
        )
        recent = rows_reader(
            "lane-start-snapshot",
            moment
            - timedelta(
                seconds=load_node_timeouts("node_remote_lane_start_orchestrator").get(
                    "snapshot_recent_window"
                )
            ),
        )
    except LedgerRowsUnreadableError as exc:
        raise LedgerSnapshotError(f"cannot read the work ledger: {exc}") from exc
    rows = sorted(
        dict.fromkeys((*durable, *recent)), key=lambda row: row.split(" | ", 1)[0]
    )
    live = "".join(f"{row}\n" for row in rows).encode("utf-8")
    members: list[tuple[str, bytes]] = [(name, live)]
    mtime = int(now())
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=3) as tar:
        for member_name, payload in members:
            info = tarfile.TarInfo(name=member_name)
            info.size = len(payload)
            info.mode = 0o444
            info.mtime = mtime
            tar.addfile(info, io.BytesIO(payload))
    tar_bytes = buf.getvalue()
    return ModelLedgerSnapshot(
        content=base64.b64encode(tar_bytes).decode("ascii"),
        ledger=name,
        ledger_bytes=len(live),
        archive_files=0,
        tar_bytes=len(tar_bytes),
    )


__all__ = [
    "LedgerSnapshotError",
    "ModelLedgerSnapshot",
    "build_ledger_snapshot",
]
