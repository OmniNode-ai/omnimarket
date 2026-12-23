# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The I/O of the host alarm: keep what each pass saw, and deliver one alarm per host (OMN-28116 AC15).

``HandlerHostIdle`` decides. This wraps the floor step, so a pass that placed lanes and one that is at its floor both end
here. Each host is its own alarm condition: the delivery ends every subject of a condition at once, and one host's recovery
must not end another's alarm.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.lab_alarm_delivery import EnumDeliveryCondition
from omnimarket.models.lane_settlement import ModelLaneHosts, ModelOpenClaim
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_host_idle import (
    ModelHostIdleRequest,
    ModelHostIdleSettings,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolFloorKeeper,
    ProtocolHostIdleDecision,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_backfill import (
    Deliver,
    send_alarm,
)

CONDITION_PREFIX = "lane_host_takes_no_lane"
STATE_FILE = "host-idle.json"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _load(path: Path) -> tuple[datetime | None, dict[str, datetime]]:
    """When lines began to wait and the hosts alarmed; an absent or broken file is a first pass."""
    try:
        kept: Mapping[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        since = kept["waiting_since"]
        return (
            _time(since) if since else None,
            {str(host): _time(at) for host, at in kept["alarmed"].items()},
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, {}


def _time(text: str) -> datetime:
    return datetime.strptime(text, _STAMP).replace(tzinfo=UTC)


def _save(path: Path, since: datetime | None, alarmed: Mapping[str, datetime]) -> None:
    scratch = path.with_name(f".{path.name}.tmp")
    scratch.write_text(
        json.dumps(
            {
                "waiting_since": f"{since:{_STAMP}}" if since else "",
                "alarmed": {host: f"{at:{_STAMP}}" for host, at in alarmed.items()},
            }
        ),
        encoding="utf-8",
    )
    scratch.replace(path)


def _taken(
    claims: tuple[ModelOpenClaim, ...], probe_prefixes: tuple[str, ...]
) -> dict[str, datetime]:
    taken: dict[str, datetime] = {}
    for claim in claims:
        if not claim.lane.startswith(probe_prefixes):
            taken[claim.host] = max(claim.at, taken.get(claim.host, claim.at))
    return taken


def host_watch(
    keep_floor: ProtocolFloorKeeper,
    read_hosts: Callable[[], ModelLaneHosts],
    now: Callable[[], datetime],
    state_dir: Path,
    deliver: Deliver,
    decision: ProtocolHostIdleDecision,
) -> ProtocolFloorKeeper:
    """The floor step, then the host alarm. A refused pass says nothing of the hosts, so it leaves their state as it was."""
    settings = ModelHostIdleSettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "host_idle")
    )
    state_file = state_dir / STATE_FILE

    def keep(reading: ModelFloorBackfillRequest, /) -> ModelFloorBackfillResult:
        result = keep_floor(reading)
        if reading.refusal:
            return result
        try:
            hosts = tuple(host.name for host in read_hosts().hosts)
        except LaneQueueInputError as exc:
            return result.model_copy(
                update={"unread": (*result.unread, f"lane-hosts: {exc}"[:200])}
            )
        since, alarmed = _load(state_file)
        at = now().astimezone(UTC)
        plan = decision.handle(
            ModelHostIdleRequest(
                now=at,
                after_s=settings.after_s,
                hosts=hosts,
                waiting=reading.pending > 0 and reading.count < reading.floor,
                waiting_since=since,
                taken_at=_taken(reading.remote_claims, settings.probe_prefixes),
                alarmed=alarmed,
            )
        )
        said: list[str] = []
        for host in plan.recovered:
            failure = send_alarm(
                deliver,
                EnumDeliveryCondition.OK,
                f"{host} takes lanes again",
                condition=f"{CONDITION_PREFIX}_{host}",
                subject=host,
            )
            if not failure:
                del alarmed[host]
            said.append(f"{host}: took a lane again{_undelivered(failure)}")
        for alarm in plan.alarms:
            failure = send_alarm(
                deliver,
                EnumDeliveryCondition.ALARM,
                alarm.detail,
                condition=f"{CONDITION_PREFIX}_{alarm.host}",
                subject=alarm.host,
            )
            if not failure:
                alarmed[alarm.host] = at
            said.append(f"{alarm.detail}{_undelivered(failure)}")
        _save(state_file, plan.waiting_since, alarmed)
        return result.model_copy(update={"host_alarms": tuple(said)})

    return keep


def _undelivered(failure: str) -> str:
    return f" (undelivered: {failure})" if failure else ""


__all__ = ["CONDITION_PREFIX", "STATE_FILE", "host_watch"]
