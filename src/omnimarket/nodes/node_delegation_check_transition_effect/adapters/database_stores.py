# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's two records as tables over an injected DatabaseAdapter: the transitions already raised and the dev builds seen (OMN-17427)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    EnumChangeKind,
    ModelChange,
    ModelRebuildCompletedObserved,
)
from omnimarket.protocols.protocol_projection_database_sync import DatabaseAdapter

SEEN = "delegation_check_regression_seen"
DEV_BUILDS = "delegation_check_dev_builds"


@contextmanager
def _unreadable(table: str) -> Iterator[None]:
    """The ports' contract is OSError (the composite change source names a gap on it); a database failure is the same kind of refusal."""
    try:
        yield
    except OSError:
        raise
    except Exception as exc:
        raise OSError(f"{table}: {type(exc).__name__}: {str(exc)[:160]}") from exc


class DatabaseSeenStore:
    """The ids of the transitions already raised, one row each. A database failure raises OSError."""

    def __init__(self, database: DatabaseAdapter) -> None:
        self._db = database

    def seen(self, event_id: str) -> bool:
        with _unreadable(SEEN):
            return bool(self._db.query(SEEN, {"event_id": event_id}, limit=1))

    def record(self, event_id: str) -> None:
        # recorded_at is the column's own default; the row carries only the id, so a repeat is the same row.
        with _unreadable(SEEN):
            self._db.upsert(SEEN, "event_id", {"event_id": event_id})


class DatabaseDevBuildStore:
    """One row per rebuild the deploy agent completed on the watched lane. A database failure raises OSError."""

    def __init__(self, database: DatabaseAdapter) -> None:
        self._db = database

    def append(self, build: ModelRebuildCompletedObserved) -> None:
        with _unreadable(DEV_BUILDS):
            self._db.upsert(
                DEV_BUILDS,
                "build_key",
                {
                    "build_key": f"{build.runtime_lane}@{build.git_sha}@{build.completed_at.isoformat()}",
                    "git_sha": build.git_sha,
                    "completed_at": build.completed_at,
                    "runtime_lane": build.runtime_lane,
                    "requested_git_ref": build.requested_git_ref,
                },
            )

    def between(self, start: datetime, end: datetime) -> tuple[ModelChange, ...]:
        changes: list[ModelChange] = []
        with _unreadable(DEV_BUILDS):
            rows = self._db.query(DEV_BUILDS, None, order_by="completed_at")
        for row in rows:
            completed_at = _as_datetime(row["completed_at"])
            if start < completed_at <= end:
                git_sha = str(row["git_sha"])
                ref = row.get("requested_git_ref")
                changes.append(
                    ModelChange(
                        kind=EnumChangeKind.DEV_BUILD,
                        at=completed_at,
                        ref=git_sha,
                        summary=f"{row['runtime_lane']} rebuild at {str(ref) if ref else git_sha[:12]}",
                    )
                )
        return tuple(changes)


def _as_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))
