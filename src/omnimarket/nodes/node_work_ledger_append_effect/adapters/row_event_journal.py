# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The row events of a request the database accepted, journalled for the bus (OMN-19609).

On the file the ledger command emitted one event per accepted row through the hook-emit journal, and the
resident drainer published it on the row topics that the projections consume. On the database the serve
accepts the row, so the serve emits it: the same envelope (``ledger_id``, ``row_id`` as the sha256 of the
trimmed row, ``row_timestamp``, ``row_type``, ``raw_row``, ``source``, ``ledger_seq``) through the same
journal appender, so topic fan-out stays the shared event registry's. The database already holds the row,
so a consumer that projects it again changes nothing, and an emit that fails is logged, never retried into
a second row.

Configuration, fail-fast: the appender is ``ONEX_LEDGER_EMIT_APPENDER`` or the plugin's
``hook_emit_append.py`` under the registry root; the journal directory is ``ONEX_HOOK_EMIT_JOURNAL_DIR``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from omnimarket.handlers.ledger_row_grammar import CANONICAL_TYPES
from omnimarket.models.work_ledger_append import ModelBusAppend

logger = logging.getLogger(__name__)

LEDGER_ID = "rolling-work-ledger"
SOURCE = "work-ledger-serve"
ACCEPTED_ROW_EVENT_TYPE = "work.ledger.row_accepted"
ACCEPTED_ROW_SOURCE = "live"
APPENDER_ENV = "ONEX_LEDGER_EMIT_APPENDER"
REGISTRY_ENV = "OMNI_HOME"
JOURNAL_DIR_ENV = "ONEX_HOOK_EMIT_JOURNAL_DIR"
APPENDER_RELATIVE = "omniclaude/plugins/onex/hooks/lib/hook_emit_append.py"
APPENDER_TIMEOUT_S = 10.0
_ROW_START = re.compile(
    r"^(?P<stamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| (?P<type>[^|]*?)\s*(?:\||$)"
)


class RowEventJournalConfigError(RuntimeError):
    """The appender or the journal directory is not configured."""


@dataclass(frozen=True)
class RowEvent:
    event_type: str
    row_id: str
    payload_json: str


def _split_rows(rows: str) -> list[str]:
    blocks: list[list[str]] = []
    for line in rows.splitlines():
        if _ROW_START.match(line):
            blocks.append([line])
        elif blocks and line.strip():
            blocks[-1].append(line)
    return ["\n".join(block).strip() for block in blocks]


def events_for_rows(
    rows: str, *, first_seq: int, source: str = SOURCE
) -> list[RowEvent]:
    """A typed event and an accepted-row event per canonical row, numbered from ``first_seq`` in order; other rows make none."""
    events: list[RowEvent] = []
    seq = first_seq
    for raw in _split_rows(rows):
        match = _ROW_START.match(raw.splitlines()[0])
        if match is None:
            continue
        row_type = match.group("type")
        row_seq = seq
        seq += 1
        if row_type not in CANONICAL_TYPES:
            continue
        row_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        body: dict[str, str | int] = {
            "ledger_id": LEDGER_ID,
            "row_id": row_id,
            "row_timestamp": match.group("stamp"),
            "row_type": row_type,
            "raw_row": raw,
            "source": source,
            "ledger_seq": row_seq,
        }
        events.append(
            RowEvent(
                event_type=f"work.ledger.{row_type.lower().replace('-', '_')}",
                row_id=row_id,
                payload_json=json.dumps(body, sort_keys=True),
            )
        )
        # OMN-26316: the projection, the render node and the inbox spool read the accepted-row topic only
        # (OMN-25630), so each accepted row is journalled there once as well, with the sequence the serve gave.
        accepted_body: dict[str, str | int] = {
            "ledger_id": LEDGER_ID,
            "row_id": row_id,
            "raw_row": raw,
            "source": ACCEPTED_ROW_SOURCE,
            "ledger_seq": row_seq,
        }
        events.append(
            RowEvent(
                event_type=ACCEPTED_ROW_EVENT_TYPE,
                row_id=row_id,
                payload_json=json.dumps(accepted_body, sort_keys=True),
            )
        )
    return events


class JournalAcceptedSink:
    """Journals the row events of each accepted request through the hook-emit appender."""

    def __init__(
        self, appender: Path, journal_dir: Path, *, source: str = SOURCE
    ) -> None:
        self._appender = appender
        self._journal_dir = journal_dir
        self._source = source

    @classmethod
    def from_environment(
        cls, environ: Mapping[str, str] | None = None
    ) -> JournalAcceptedSink:
        env = os.environ if environ is None else environ
        named = env.get(APPENDER_ENV, "").strip()
        registry_root = env.get(REGISTRY_ENV, "").strip()
        if named:
            appender = Path(named)
        elif registry_root:
            appender = Path(registry_root) / APPENDER_RELATIVE
        else:
            raise RowEventJournalConfigError(
                f"neither {APPENDER_ENV} nor {REGISTRY_ENV} is set: no row event appender (no default)"
            )
        if not appender.is_file():
            raise RowEventJournalConfigError(
                f"row event appender not found at {appender}"
            )
        journal = env.get(JOURNAL_DIR_ENV, "").strip()
        if not journal:
            raise RowEventJournalConfigError(
                f"{JOURNAL_DIR_ENV} is not set (no default)"
            )
        return cls(appender, Path(journal))

    def accepted(self, landed: ModelBusAppend) -> None:
        for event in events_for_rows(
            landed.rows, first_seq=landed.ledger_seqs[0], source=self._source
        ):
            argv = [
                sys.executable,
                str(self._appender),
                "--event-type",
                event.event_type,
                "--payload",
                event.payload_json,
                "--correlation-id",
                event.row_id,
                "--journal-dir",
                str(self._journal_dir),
            ]
            try:
                done = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=APPENDER_TIMEOUT_S,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                logger.error(
                    "row event %s for request %s not journalled: %s",
                    event.row_id,
                    landed.request_id,
                    type(exc).__name__,
                )
                continue
            if done.returncode != 0:
                logger.error(
                    "row event %s for request %s not journalled: appender exit %s %s",
                    event.row_id,
                    landed.request_id,
                    done.returncode,
                    done.stderr.strip()[-300:],
                )


__all__: list[str] = [
    "JournalAcceptedSink",
    "RowEvent",
    "RowEventJournalConfigError",
    "events_for_rows",
]
