# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The I/O of the fill's floor step: read the sources, store the accepted lines, deliver the alarm (OMN-28003 AC5).

``HandlerFloorBackfill`` decides and the queue backfill compute derives (both built by the node's entry); this reads the newest ``linear-<date>.json``, the lane queue's tickets and the run of
passes under the floor, stores each candidate line the queue's own intake accepts, and hands the alarm to the lab alarm
delivery node. A source it cannot read is named and ends nothing.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    watcher_open_changes_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
    ModelFloorBackfillSettings,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolFloorDecision,
    ProtocolFloorKeeper,
    ProtocolQueueBackfill,
)

ALARM_CONDITION = "lane_fill_under_floor"
ALARM_SUBJECT = "lab-fill"
STATE_FILE = "under-floor.json"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_SNAPSHOT_NAME = re.compile(r"linear-\d{4}-\d{2}-\d{2}\.json")

Deliver = Callable[[ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult]


class SnapshotUnreadError(Exception):
    """The ticket snapshot could not be read; the text is the reason."""


def _newest_snapshot(
    directories: tuple[Path, ...], now: datetime, max_age_s: int
) -> Path:
    """The newest ``linear-<date>.json`` of the declared directories, readable and fresh."""
    found = [
        path
        for directory in directories
        for path in directory.glob("linear-*.json")
        if _SNAPSHOT_NAME.fullmatch(path.name)
    ]
    if not found:
        raise SnapshotUnreadError("no linear-<date>.json in the snapshot directory")
    newest = max(found, key=lambda path: path.name)
    try:
        with newest.open("rb") as handle:
            handle.read(1)
        age = now.timestamp() - newest.stat().st_mtime
    except OSError as exc:
        raise SnapshotUnreadError(
            f"{newest.name} not readable ({type(exc).__name__})"
        ) from exc
    if age > max_age_s:
        raise SnapshotUnreadError(
            f"stale: {newest.name} is {int(age // 3600)} hours old"
        )
    return newest


def _read_snapshot(path: Path) -> ModelFloorSnapshot:
    try:
        read = json.loads(path.read_text(encoding="utf-8"))
        written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        return ModelFloorSnapshot(
            operator=str(read["operator"]),
            read_at=written.strftime(_STAMP),
            issues=tuple(read["issues"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotUnreadError(
            f"{path.name} unparseable ({type(exc).__name__})"
        ) from exc


def _watcher_unread(env: Mapping[str, str]) -> str:
    path = env.get(WATCHER_STATE_ENV, "").strip()
    if not path:
        return f"{WATCHER_STATE_ENV} is not set"
    try:
        json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"the watcher state is not readable ({type(exc).__name__})"
    return ""


def _queued_tickets(queue: HandlerFloorFillWorkQueue) -> tuple[str, ...]:
    """The ticket cell of every line the queue holds, in any state."""
    named: set[str] = set()
    for name in queue.rows():
        cells = (queue.document(name) or "").split("\t")
        if len(cells) > 1:
            named.add(cells[1])
    return tuple(sorted(named))


def _load_state(path: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def _save_state(path: Path, passes: int, *, attempted: bool, delivered: bool) -> None:
    scratch = path.with_name(f".{path.name}.tmp")
    scratch.write_text(
        json.dumps(
            {"passes_under": passes, "attempted": attempted, "delivered": delivered}
        ),
        encoding="utf-8",
    )
    scratch.replace(path)


def _send(deliver: Deliver, outcome: EnumDeliveryCondition, detail: str) -> str:
    """Hand one reading to the delivery node; answers why it was not delivered, else empty."""
    alarms: tuple[ModelLabAlarm, ...] = ()
    if outcome is EnumDeliveryCondition.ALARM:
        alarms = (
            ModelLabAlarm(
                condition=ALARM_CONDITION, subject=ALARM_SUBJECT, detail=detail
            ),
        )
    try:
        result = deliver(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid.uuid4()),
                condition=ALARM_CONDITION,
                outcome=outcome,
                alarms=alarms,
                evidence=detail,
            )
        )
    except (OSError, ValueError, RuntimeError, NodeOverlayError) as exc:
        return f"{type(exc).__name__}: {exc}"[:200]
    if result.outcome is EnumDeliveryOutcome.FAILED:
        return result.failure[:200] or "the delivery failed"
    return ""


def floor_keeper(
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    state_dir: Path,
    snapshot_dirs: tuple[Path, ...],
    deliver: Deliver,
    decision: ProtocolFloorDecision,
    backfill: ProtocolQueueBackfill,
) -> ProtocolFloorKeeper:
    """The floor step of one pass."""
    settings = ModelFloorBackfillSettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "floor_backfill")
    )
    state_file = state_dir / STATE_FILE

    def keep(reading: ModelFloorBackfillRequest, /) -> ModelFloorBackfillResult:
        state = _load_state(state_file)
        attempted = bool(state.get("attempted"))
        delivered = bool(state.get("delivered"))
        if reading.count >= reading.floor:
            # End the delivery's episode; when that cannot be said the state is kept, so a later pass says it.
            if attempted and _send(
                deliver,
                EnumDeliveryCondition.OK,
                f"the lab fill is at its floor: count={reading.count} floor={reading.floor}",
            ):
                _save_state(state_file, 0, attempted=True, delivered=delivered)
            elif state:
                _save_state(state_file, 0, attempted=False, delivered=False)
            return ModelFloorBackfillResult(
                count=reading.count, floor=reading.floor, passes_under=0
            )

        unread: list[str] = []
        snapshot: ModelFloorSnapshot | None = None
        queued: tuple[str, ...] = ()
        derive = not reading.refusal and reading.pending == 0
        try:
            path = _newest_snapshot(snapshot_dirs, now(), settings.snapshot_max_age_s)
            if derive:
                snapshot = _read_snapshot(path)
        except SnapshotUnreadError as exc:
            unread.append(f"linear-snapshot: {exc}")
        if watcher := _watcher_unread(env):
            unread.append(f"pr-watcher: {watcher}")
        if reading.refusal:
            unread.append(f"fill-pass: refused {reading.refusal}")
        if snapshot is not None:
            try:
                queued = _queued_tickets(queue)
            except (OSError, ValueError, RuntimeError) as exc:
                unread.append(f"lane-queue: {type(exc).__name__}")
                snapshot = None

        plan = decision.handle(
            ModelFloorPlanRequest(
                reading=reading,
                alarm_after_passes=settings.alarm_after_passes,
                passes_before=int(state.get("passes_under", 0)),
                alarm_delivered=delivered,
                snapshot=snapshot,
                queued_tickets=queued,
                unread=tuple(unread),
            )
        )

        skipped: Counter[str] = Counter(plan.skipped)
        accepted: dict[str, str] = {}
        open_changes = watcher_open_changes_reader(env)
        try:
            candidates: list[str] = []
            if plan.facts is not None:
                derived = backfill.handle(plan.facts)
                skipped.update(each.reason for each in derived.skipped)
                candidates = [line.tsv for line in derived.lines]
            for line in candidates:
                if len(accepted) >= reading.floor - reading.count:
                    break
                taken, refused = split_lines(
                    line, require_read_at=True, open_changes=open_changes
                )
                if refused:
                    skipped["intake-refused"] += 1
                accepted.update(taken)
            if accepted:
                queue.enqueue_documents(accepted)
                loaded = now().astimezone(UTC).strftime(_STAMP)
                for lane in accepted:
                    queue.put_document(LOADED_AT_PREFIX + lane, loaded)
        except (OSError, ValueError, RuntimeError, NodeOverlayError) as exc:
            accepted = {}
            unread.append(f"lane-queue: {type(exc).__name__}: {exc}"[:200])

        alarm, failure = "", ""
        if plan.alarm_detail:
            attempted = True
            failure = _send(deliver, EnumDeliveryCondition.ALARM, plan.alarm_detail)
            delivered = not failure
            alarm = "undelivered" if failure else "delivered"
        _save_state(
            state_file, plan.passes_under, attempted=attempted, delivered=delivered
        )
        return ModelFloorBackfillResult(
            count=reading.count,
            floor=reading.floor,
            passes_under=plan.passes_under,
            stored=tuple(accepted),
            skipped=dict(skipped),
            unread=tuple(unread),
            alarm=alarm,
            alarm_failure=failure,
        )

    return keep


__all__ = ["ALARM_CONDITION", "STATE_FILE", "Deliver", "floor_keeper"]
