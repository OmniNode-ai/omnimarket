# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put a fresh settings-store snapshot in the runner-placement hook's file when that file is missing or stale.

A collaborator's GitHub login cannot read the organisation Actions variables (HTTP 403), so the hook cannot
build a snapshot of its own. The publisher's twelve-hourly tick writes the trimmed snapshot to the settings store
(overlay ``prrp_variables_snapshot``); this step copies that record to the hook's file only when the file does not
already answer: a fresh local file is kept and the store is not read. A record that is unreadable, stale, dated
ahead or not a valid snapshot is refused and the file is left as it was, so the hook still refuses on its own.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_prrp_variables_snapshot_overlay import (
    ModelPrrpVariablesSnapshotOverlay,
)

from ..models import ModelPrrpSnapshotFetchRequest, ModelPrrpSnapshotFetchResult

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A record dated slightly ahead of this host's clock is skew, not forgery.
_CLOCK_SKEW = timedelta(minutes=5)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    scratch.write_bytes(data)
    scratch.replace(path)


def _problem(
    record: object, now: datetime, max_age_hours: float
) -> tuple[str, ModelPrrpVariablesSnapshotOverlay | None]:
    """Why the record does not answer, with the validated model when it does."""
    try:
        model = ModelPrrpVariablesSnapshotOverlay.model_validate(record)
    except ValidationError as error:
        return (
            f"the record is not a valid snapshot ({error.error_count()} problems: {error.errors()[0]['msg']})",
            None,
        )
    captured = datetime.strptime(model.captured_at, _TIME_FORMAT).replace(tzinfo=UTC)
    age = now - captured
    if age < -_CLOCK_SKEW:
        return f"the record is dated in the future ({model.captured_at})", None
    if age > timedelta(hours=max_age_hours):
        return (
            f"the record is stale: captured {model.captured_at}, limit {max_age_hours:g}h",
            None,
        )
    return "", model


class HandlerPrrpSnapshotFetch:
    """``read_store`` returns the store's document for the declared overlay or raises."""

    def __init__(
        self,
        read_store: Callable[[], Mapping[str, Any]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._read_store = read_store
        self._now = now or (lambda: datetime.now(UTC))

    def handle(
        self, request: ModelPrrpSnapshotFetchRequest
    ) -> ModelPrrpSnapshotFetchResult:
        now = self._now()
        try:
            local = json.loads(request.destination.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            local = None
        if local is not None:
            problem, model = _problem(local, now, request.max_age_hours)
            if model is not None:
                return ModelPrrpSnapshotFetchResult(
                    outcome="kept-local", captured_at=model.captured_at
                )
        if self._read_store is None:
            return ModelPrrpSnapshotFetchResult(
                outcome="refused", detail="no settings store reader is wired"
            )
        try:
            record = dict(self._read_store())
        except Exception as error:  # the store reader raises its own typed errors; none may end the hook's run
            return ModelPrrpSnapshotFetchResult(
                outcome="refused",
                detail=f"the settings store could not be read ({error})",
            )
        problem, model = _problem(record, now, request.max_age_hours)
        if model is None:
            return ModelPrrpSnapshotFetchResult(outcome="refused", detail=problem)
        body = model.model_dump(by_alias=True, mode="json")
        _write_atomic(
            request.destination,
            (json.dumps(body, indent=2, sort_keys=True) + "\n").encode(),
        )
        return ModelPrrpSnapshotFetchResult(
            outcome="fetched", captured_at=model.captured_at
        )


def fetch_main(argv: Sequence[str], handler: HandlerPrrpSnapshotFetch) -> int:
    """``fetch``: fill the hook's snapshot file from the settings store when it is missing or stale (exit 1 on refusal)."""
    parser = argparse.ArgumentParser(prog="onex-prrp-snapshot-publish fetch")
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    args = parser.parse_args(argv)
    result = handler.handle(
        ModelPrrpSnapshotFetchRequest(
            destination=args.destination, max_age_hours=args.max_age_hours
        )
    )
    if result.outcome == "refused":
        sys.stderr.write(f"prrp_variables_snapshot fetch: REFUSED {result.detail}\n")
        return 1
    sys.stdout.write(
        f"prrp_variables_snapshot fetch: {result.outcome} captured_at={result.captured_at}\n"
    )
    return 0
