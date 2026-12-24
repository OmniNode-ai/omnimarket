# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tell the operator when the spool has set events aside (OMN-28236).

A quarantined record is not sent until someone replays it, and nothing read the quarantine. After a drain the node
asks the lab alarm's delivery to raise one alarm per host, topic and reason for each day on which something new was
set aside. The delivery is edge-triggered, so a request is sent only when that set of subjects changes, and an
emptied quarantine sends one OK that ends the episodes. No payload and no refusal detail leaves the host.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)

logger = logging.getLogger(__name__)

CONDITION = "emit_events_set_aside"
#: A request the broker did not take is tried again after this long, not on the next drain.
RETRY_AFTER = timedelta(minutes=5)

_read_cache: dict[Path, tuple[int, dict[str, int]]] = {}


def quarantine_subjects(quarantine_dir: Path, host: str) -> dict[str, int]:
    """Alarm subject to number of records set aside under it; the directory is re-read only after it changes."""
    try:
        changed = quarantine_dir.stat().st_mtime_ns
    except OSError:
        return {}
    cached = _read_cache.get(quarantine_dir)
    if cached is not None and cached[0] == changed:
        return cached[1]
    days: dict[tuple[str, str], list[str]] = {}
    for path in quarantine_dir.glob("*.reason.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            key = (str(data["topic"]), str(data["reason_code"]))
            day = str(data["quarantined_at"])[:10]
        except (OSError, ValueError, KeyError, TypeError):
            key, day = ("unknown-topic", "unreadable_reason_file"), "unknown-day"
        days.setdefault(key, []).append(day)
    counts = Counter(
        {
            f"{host} {topic} {reason} {max(seen)}": len(seen)
            for (topic, reason), seen in days.items()
        }
    )
    _read_cache[quarantine_dir] = (changed, dict(counts))
    return dict(counts)


def _request(
    current: dict[str, int], reported: set[str], quarantine_dir: Path
) -> ModelLabAlarmDeliveryRequest:
    correlation = str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"{CONDITION}:{sorted(current)}:{uuid.uuid4()}")
    )
    if not current:
        return ModelLabAlarmDeliveryRequest(
            correlation_id=correlation,
            condition=CONDITION,
            outcome=EnumDeliveryCondition.OK,
            evidence="the emit spool quarantine is empty",
        )
    return ModelLabAlarmDeliveryRequest(
        correlation_id=correlation,
        condition=CONDITION,
        outcome=EnumDeliveryCondition.ALARM,
        alarms=tuple(
            ModelLabAlarm(
                condition=CONDITION,
                subject=subject,
                detail=(
                    f"{count} event(s) set aside and not sent until replayed: {subject}. "
                    f"Files: {quarantine_dir}"
                ),
            )
            for subject, count in sorted(current.items())
        ),
        cleared_subjects=tuple(sorted(reported - set(current))),
        evidence=f"{sum(current.values())} record(s) in the emit spool quarantine",
    )


def report_quarantine(
    quarantine_dir: Path,
    state_path: Path,
    *,
    host: str,
    topic: str,
    publish: Callable[..., None],
    now: datetime,
) -> None:
    """Publish one delivery request when the set of alarming subjects differs from the last one the broker took."""
    current = quarantine_subjects(quarantine_dir, host)
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        reported = {str(subject) for subject in state.get("subjects", [])}
        failed_at = state.get("failed_at")
        if failed_at and now - datetime.fromisoformat(failed_at) < RETRY_AFTER:
            return
    except (OSError, ValueError, TypeError, AttributeError):
        reported = set()
    if set(current) == reported:
        return
    request = _request(current, reported, quarantine_dir)
    envelope = ModelEventEnvelope[dict[str, object]](
        payload=request.model_dump(mode="json"),
        correlation_id=uuid.UUID(request.correlation_id),
        event_type=topic,
    )
    kept: dict[str, object] = {"subjects": sorted(current), "failed_at": None}
    try:
        publish(
            topic,
            envelope.model_dump(mode="json"),
            key=request.condition,
            correlation_id=request.correlation_id,
        )
    except Exception as exc:
        logger.warning(
            "The quarantine alarm was not published (%s); it is tried again in %s",
            type(exc).__name__,
            RETRY_AFTER,
        )
        kept = {"subjects": sorted(reported), "failed_at": now.isoformat()}
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(f".tmp-{os.getpid()}")
        tmp.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(tmp, state_path)
    except OSError:
        logger.warning("Could not keep the quarantine alarm state", exc_info=True)
