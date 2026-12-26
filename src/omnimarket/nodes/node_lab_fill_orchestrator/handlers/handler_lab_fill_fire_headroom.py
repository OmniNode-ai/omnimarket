# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabFillFireHeadroom: a lab-fill fire becomes one headroom plan request (OMN-20867).

The fire route of node_lab_fill_orchestrator. node_lab_fill_plan_compute publishes a
lab-fill fire (ModelScheduledFire) on its fired topic when the runtime tick opens a
lab-fill window, beside the plans; every record there reaches this route and only a fire
is acted on. This handler takes the newest capacity reading of every pool host the node
holds, stamps the assembly time and emits one ModelLabFillFireHeadroomRequest, as an
envelope naming the compute's fire-plan topic, whose result leaves on the decided or the
failure terminal.

The tick topic republishes a tick, so the same fire arrives more than once: a fire_id
already planned emits nothing. The bounded memory answers within one process; the
request's correlation id is derived from the fire_id, so a copy emitted after a restart
names the same fire. Fires of other workflows are ignored. Effect work is not dispatched
here.

A decided dispatch plan becomes one unit command or one refusal per item (OMN-28431).

The rule for one planned item is a table, tried in order:

1. it is not a record: refused;
2. it declares no work unit: refused, it names no work;
3. its work unit does not validate: refused;
4. it names no lane or no host: refused;
5. the unit command does not validate: refused;
6. otherwise: one planned-unit event carrying the unit command.

The id is derived from the item's own facts. This process emits a unit once; after a
restart it emits it again, and node_lab_fill_unit_reducer, which keeps a row per
unit, says ``sent`` once, so no second command is sent.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.models.model_lab_fill_fire_headroom import (
    ModelLabFillDecidedRecord,
    ModelLabFillFireHeadroomRequest,
)
from omnimarket.models.model_lab_fill_work_unit import (
    ModelLabFillUnitPlanned,
    ModelLabFillUnitRefused,
    ModelLabFillWorkUnit,
)
from omnimarket.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
    request_digest,
)

from ..models import ModelLabFillOrchestratorConfig
from .contract_config import (
    fire_plan_topic,
    orchestrator_config,
    planned_topic,
    refused_topic,
)
from .handler_lab_fill_host_readings import LAB_HOST_READINGS, LabHostReadings


def fire_correlation_id(fire_id: str) -> uuid.UUID:
    """The same fire always names the same correlation id."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"omnimarket:lab-fill-fire:{fire_id}")


def unit_id(lane: str, ticket: str, revision: str) -> str:
    """The unit key: plan, ticket and revision. The plan is named by the lane,
    which carries its run tag; a dispatch plan has no id of its own. The host is
    not part of it: a unit keeps the host of its first stored assignment (OMN-28560).
    """
    name = f"omnimarket:lab-fill-unit:{json.dumps([lane, ticket, revision])}"
    return f"lf-{uuid.uuid5(uuid.NAMESPACE_URL, name).hex}"


def refusal_id(item: object) -> str:
    """The same refused item always names the same record."""
    name = json.dumps(item, sort_keys=True, default=str)
    return f"lf-{uuid.uuid5(uuid.NAMESPACE_URL, f'omnimarket:lab-fill-refused:{name}').hex}"


def _sight_key(decided: ModelLabWorkUnitRequest | ModelLabFillUnitRefused) -> str:
    """The unit and its request, the host aside: a changed request is heard again,
    so the stored row records its refusal (OMN-28560).
    """
    if isinstance(decided, ModelLabFillUnitRefused):
        return decided.work_unit_id
    hostless = decided.model_copy(update={"target_host": ""})
    return f"{decided.work_unit_id}:{request_digest(hostless)}"


def _fields(error: ValidationError) -> str:
    """The names of the fields a model rejected, without their values."""
    names = {
        ".".join(str(part) for part in e["loc"]) or "value" for e in error.errors()
    }
    return ", ".join(sorted(names))


def start_or_refusal(
    item: object,
) -> ModelLabWorkUnitRequest | ModelLabFillUnitRefused:
    """One planned item in, its unit command or the reason it has none."""
    facts: Mapping[object, object] = item if isinstance(item, Mapping) else {}
    lane = str(facts.get("lane") or "")
    host = str(facts.get("host") or "")

    def refused(reason: str) -> ModelLabFillUnitRefused:
        return ModelLabFillUnitRefused(
            work_unit_id=refusal_id(item),
            lane=lane,
            ticket=str(facts.get("ticket") or ""),
            host=host,
            refused_reason=reason,
        )

    if not isinstance(item, Mapping):
        return refused("the planned item is not a record")
    declared = facts.get("work_unit") or facts.get("workUnit")
    if not declared:
        return refused("the planned item names no work unit")
    try:
        unit = ModelLabFillWorkUnit.model_validate(declared)
    except ValidationError as error:
        return refused(f"the work unit is invalid: {_fields(error)}")
    missing = [name for name, value in (("lane", lane), ("host", host)) if not value]
    if missing:
        return refused(f"the planned item names no {' and no '.join(missing)}")
    try:
        return ModelLabWorkUnitRequest(
            work_unit_id=unit_id(lane, str(facts.get("ticket") or ""), unit.commit_sha),
            target_host=host,
            repo=unit.repo,
            commit_sha=unit.commit_sha,
            argv=list(unit.argv),
            kind=unit.kind,
            timeout_seconds=unit.timeout_seconds,
            lane=lane,
            need_tools=list(unit.need_tools),
        )
    except ValidationError as error:
        return refused(f"the unit command is invalid: {_fields(error)}")


class HandlerLabFillFireHeadroom:
    """ORCHESTRATOR handler: a fire becomes a plan request, a dispatch plan its units."""

    def __init__(
        self,
        readings: LabHostReadings | None = None,
        config: ModelLabFillOrchestratorConfig | None = None,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self._readings = LAB_HOST_READINGS if readings is None else readings
        self._cfg = config or orchestrator_config()
        self._topic = fire_plan_topic()
        self._now = now
        self._planned: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def _first_sight(self, fire_id: str) -> bool:
        with self._lock:
            if fire_id in self._planned:
                self._planned.move_to_end(fire_id)
                return False
            self._planned[fire_id] = None
            while len(self._planned) > self._cfg.max_fires_remembered:
                self._planned.popitem(last=False)
            return True

    def _unit_events(self, plan: object) -> tuple[ModelEventEnvelope[object], ...]:
        """Each planned item's unit or refusal, once per process and request."""
        items = plan if isinstance(plan, (list, tuple)) else ()
        out: list[ModelEventEnvelope[object]] = []
        for item in items:
            decided = start_or_refusal(item)
            if not self._first_sight(_sight_key(decided)):
                continue
            payloads: tuple[tuple[object, str], ...]
            if isinstance(decided, ModelLabFillUnitRefused):
                payloads = ((decided, refused_topic()),)
            else:
                planned = ModelLabFillUnitPlanned(
                    work_unit_id=decided.work_unit_id,
                    ticket=str(item.get("ticket") or ""),
                    command=decided,
                )
                payloads = ((planned, planned_topic()),)
            correlation_id = uuid.uuid5(uuid.NAMESPACE_URL, decided.work_unit_id)
            out.extend(
                ModelEventEnvelope(
                    payload=payload, correlation_id=correlation_id, event_type=topic
                )
                for payload, topic in payloads
            )
        return tuple(out)

    def handle(self, request: ModelLabFillDecidedRecord) -> ModelHandlerOutput[None]:
        fire = request.as_fire()
        key = fire.fire_id if fire is not None else request.model_dump_json()
        correlation_id = fire_correlation_id(key)
        events: tuple[ModelEventEnvelope[object], ...] = ()
        if fire is None:
            events = self._unit_events((request.model_extra or {}).get("dispatch"))
        elif fire.workflow == self._cfg.workflow and self._first_sight(fire.fire_id):
            plan_request = ModelLabFillFireHeadroomRequest(
                fire=fire,
                observed_at=self._now(),
                readings=self._readings.snapshot(),
                max_lanes=self._cfg.max_lanes,
            )
            envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
                payload=plan_request,
                correlation_id=correlation_id,
                event_type=self._topic,
            )
            events = (envelope,)
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=correlation_id,
            correlation_id=correlation_id,
            handler_id="node_lab_fill_orchestrator.plan_lab_fill_fire",
            events=events,
        )


__all__: list[str] = ["HandlerLabFillFireHeadroom", "fire_correlation_id"]
