# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record an install ships, and a count of the reads made of each of its fields.

``handlers/operating_limits.py`` asks ``process_store`` which settings store answers this process, and reads the
shipped record only when none does. Where the
record and the count are kept is declared in the contract of ``node_overlay_store_read_effect``.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.models.model_limits_record import (
    ModelLimitsRecordRequest,
    ModelLimitsRecordResult,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

logger = logging.getLogger(__name__)

_NODE = Path(__file__).parents[1]


class InstallRecordError(RuntimeError):
    """No shipped value: the message ends the sentence "no settings store is declared"."""


class HandlerLimitsRecord:
    """Look up one record of the install's own settings file."""

    @staticmethod
    def process_store(*, own_reader: bool = False) -> ProtocolOverlayStore | None:
        """The store that answers this process's limits, or None when the shipped record does.

        The declared store, else the lab's store wherever ``onex settings get`` would find it
        (``files=True``): a lab host that declares no overlay root still names that store, so a
        record missing there refuses and is never answered from the record the install ships.
        """
        store, inputs = declared_source.resolve_process_overlay_store(
            own_reader=own_reader
        )
        if store is not None:
            return store
        lane = declared_source.resolve_lane_overlay_store(
            inputs, files=True, own_reader=own_reader
        )
        return None if lane is None else lane.store

    @staticmethod
    def declared() -> dict[str, str]:
        contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
        return {key: str(value) for key, value in contract["install_record"].items()}

    @staticmethod
    def record_path() -> Path:
        return _NODE / HandlerLimitsRecord.declared()["file"]

    @staticmethod
    def count_path() -> Path:
        return Path(HandlerLimitsRecord.declared()["count_file"]).expanduser()

    @staticmethod
    def handle(request: ModelLimitsRecordRequest) -> ModelLimitsRecordResult:
        path = HandlerLimitsRecord.record_path()
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            record = document["records"].get(request.record)
            values = (
                None
                if record is None
                else {field: entry["value"] for field, entry in record.items()}
            )
        except (
            OSError,
            UnicodeError,
            yaml.YAMLError,
            AttributeError,
            KeyError,
            TypeError,
        ):
            restore = HandlerLimitsRecord.declared()["restore"]
            raise InstallRecordError(
                f", and the install's settings record at {path} is missing or "
                f"unreadable. {restore}"
            ) from None
        return ModelLimitsRecordResult(values=values)

    @staticmethod
    def shipped(record: str) -> dict[str, object]:
        values = HandlerLimitsRecord.handle(
            ModelLimitsRecordRequest(record=record)
        ).values
        if values is None:
            raise InstallRecordError("")
        return values

    @staticmethod
    def refused_keys(exc: ValidationError) -> tuple[str, ...]:
        """The names of the keys a record was refused for, never their values."""
        errors = exc.errors(include_input=False, include_context=False)
        return tuple(
            sorted({str(e["loc"][0]) if e["loc"] else "<document>" for e in errors})
        )

    @staticmethod
    def count(record: str, fields: tuple[str, ...]) -> None:
        """Count one read of each field of a shipped record. A count that cannot be kept refuses nothing."""
        try:
            request = ModelLimitsRecordRequest(record=record)
            if HandlerLimitsRecord.handle(request).values is None:
                return
            path = HandlerLimitsRecord.count_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(sqlite3.connect(path)) as connection, connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS limit_reads(record TEXT, field TEXT, "
                    "n INTEGER NOT NULL, PRIMARY KEY(record, field))"
                )
                connection.executemany(
                    "INSERT INTO limit_reads(record, field, n) VALUES (?, ?, 1) "
                    "ON CONFLICT(record, field) DO UPDATE SET n = n + 1",
                    [(record, field) for field in fields],
                )
        except (InstallRecordError, OSError, sqlite3.Error, RuntimeError) as exc:
            logger.debug("the read of %s was not counted: %s", record, exc)

    @staticmethod
    def counts() -> dict[tuple[str, str], int]:
        path = HandlerLimitsRecord.count_path()
        if not path.exists():
            return {}
        with contextlib.closing(sqlite3.connect(path)) as connection:
            rows = connection.execute(
                "SELECT record, field, n FROM limit_reads"
            ).fetchall()
        return {(str(record), str(field)): int(n) for record, field, n in rows}


__all__ = ["HandlerLimitsRecord", "InstallRecordError"]
