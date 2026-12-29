# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab state alarm's tick on the runtime's schedule (OMN-19998).

handle takes the runtime tick. A tick inside the overlay's interval returns nothing and does not move the last-run
time; the tick that is due loads the alarm overlay, reads the lab verdicts and runs the alarm, returning the run
event. The runtime binds RuntimeLabVerdictSource, which reads the sources the runtime can reach and names the others in the
run event. A refused overlay, a missing alarm overlay or an unbound verdict source is a failed run event that names it,
never a silent skip.

The same tick asks every declared model server for its health (OMN-28118), so one that stops answering raises the same
alarm. Declared means an entry of the endpoint registry, or a local endpoint delegation routing declares; both are read
from the settings store first. A routing endpoint is asked at ``/health`` on its server root. A server that gives no
answer, or answers at or above ``not_serving_from_status``, is NOT WORKING; a serving machine that sleeps gives no answer.
A list that cannot be read is an UNKNOWN source, never a quiet run. The bounds are the ``model_server_alarm`` section of
the alarm node's contract.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.node_overlay_reader import (
    SWARM_REGISTRY_ENV,
    SWARM_REGISTRY_NODE,
    NodeOverlayError,
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.routing.routing_tiers_path import ROUTING_OVERLAY_STORE_ID
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    EMPTY_DELEGATION_ROUTING_OVERLAY,
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.floor_17a.model_floor_17a import (
    ModelAlarmOverlay,
    ModelAlarmState,
    ModelLabSourceVerdict,
    ModelLabStateAlarmRequest,
)
from omnimarket.models.model_declared_model_servers import ModelDeclaredModelServers
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.handler_lab_state_alarm import (
    HandlerLabStateAlarm,
)
from omnimarket.nodes.node_lab_state_alarm_scheduled_effect.handlers.source_runtime_lab_verdicts import (
    RuntimeLabVerdictSource,
)
from omnimarket.nodes.node_lab_state_alarm_scheduled_effect.models import (
    ModelLabStateAlarmScheduleOverlay,
)
from omnimarket.nodes.node_lab_state_alarm_scheduled_effect.protocols import (
    ProtocolLabVerdictSource,
)

NODE_NAME = "node_lab_state_alarm_scheduled_effect"

# The alarm node's declared bounds, read once as that package's data, the way ScheduleGate reads its own.
_MODEL_SERVER_BOUNDS: dict[str, Any] = yaml.safe_load(
    (files("omnimarket.nodes.node_lab_state_alarm_effect") / "contract.yaml").read_text(
        encoding="utf-8"
    )
)["model_server_alarm"]


class UnboundLabVerdictSource:
    """A verdict source that reads nothing: a run with it fails by name (kept for a profile that binds none)."""

    def read(self, now: datetime) -> tuple[ModelLabSourceVerdict, ...] | None:
        return None


class HandlerLabStateAlarmScheduled:
    """Gate on the schedule, load the alarm overlay, read the verdicts, run the alarm, return the run event."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        source: ProtocolLabVerdictSource | None = None,
        alarm: HandlerLabStateAlarm | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelLabStateAlarmScheduleOverlay, environ=environ
        )
        self._source: ProtocolLabVerdictSource = (
            source if source is not None else RuntimeLabVerdictSource(environ=environ)
        )
        self._alarm = alarm
        self._environ = environ
        self._clock = clock
        self._refusals = ScheduledOverlayRefusalLatch(NODE_NAME)
        self._state = ModelAlarmState()

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    def _model_server_verdicts(
        self, now: datetime
    ) -> tuple[tuple[ModelLabSourceVerdict, ...], int]:
        """One verdict per declared model server and one for the list they are declared in, with the servers' count."""
        bounds = _MODEL_SERVER_BOUNDS

        def verdict(
            source_id: str,
            title: str,
            state: Literal["WORKING", "NOT WORKING", "UNKNOWN"],
            reason: str = "",
        ) -> ModelLabSourceVerdict:
            return ModelLabSourceVerdict(
                id=source_id,
                title=title,
                kind="model_server",
                state=state,
                probed_at=now,
                published_at=now,
                age_s=0,
                max_age_s=bounds["verdict_max_age_s"],
                reason=reason,
                summary="",
                subjects=(),
            )

        def ask(url: str) -> int | None:
            try:
                return httpx.get(url, timeout=bounds["probe_timeout_s"]).status_code
            except (httpx.HTTPError, httpx.InvalidURL, OSError):
                return None

        list_title = "Declared model servers"
        unread: list[str] = []
        declared: dict[str, str] = {}
        registry_addresses: set[str] = set()
        try:
            registry = load_structured_overlay(
                SWARM_REGISTRY_NODE,
                ModelDeclaredModelServers,
                self._environ,
                file_env=SWARM_REGISTRY_ENV,
            )
            for entry in registry.endpoints:
                declared[entry.id] = entry.base_url.rstrip("/") + (
                    entry.health_check_path or bounds["default_health_check_path"]
                )
                registry_addresses.add(urlsplit(entry.base_url).netloc)
        except NodeOverlayNotFoundError:
            pass  # no registry is declared, which is not a list that cannot be read
        except (NodeOverlayError, OSError) as exc:
            unread.append(
                f"the endpoint registry cannot be read ({type(exc).__name__})"
            )
        try:
            routing = load_structured_overlay(
                ROUTING_OVERLAY_STORE_ID,
                ModelDelegationRoutingOverlay,
                self._environ,
                files=False,
                default=EMPTY_DELEGATION_ROUTING_OVERLAY,
            )
            local = routing.local_endpoints
            asked_addresses = set(registry_addresses)
            for backend in local.backends if local else ():
                parts = urlsplit(backend.endpoint_url or "")
                if parts.netloc in asked_addresses or backend.backend_id in declared:
                    continue
                asked_addresses.add(parts.netloc)
                declared[backend.backend_id] = (
                    f"{parts.scheme}://{parts.netloc}"
                    f"{bounds['default_health_check_path']}"
                )
        except (NodeOverlayError, OSError) as exc:
            unread.append(
                f"the local endpoints routing declares cannot be read ({type(exc).__name__})"
            )
        if not declared and not unread:
            return (), 0
        # All at once, so silent servers cost one time limit together and not one each.
        with ThreadPoolExecutor(max_workers=max(1, len(declared))) as pool:
            answers = tuple(pool.map(ask, declared.values()))
        verdicts = [
            verdict(
                "model_servers",
                list_title,
                "UNKNOWN" if unread else "WORKING",
                "; ".join(unread),
            )
        ]
        for server, status in zip(declared, answers, strict=True):
            serving = status is not None and status < bounds["not_serving_from_status"]
            note = (
                "no answer to its health check"
                if status is None
                else f"its health check answered HTTP {status}"
            )
            verdicts.append(
                verdict(
                    f"model_server_{re.sub(r'[^a-z0-9_]', '_', server.lower())}",
                    f"Model server {server}",
                    "WORKING" if serving else "NOT WORKING",
                    "" if serving else f"{server}: {note}",
                )
            )
        return tuple(verdicts), len(declared)

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelLabStateAlarmScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a lab state alarm schedule overlay"
                )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        try:
            alarm_overlay = load_structured_overlay(
                overlay.alarm_overlay_id, ModelAlarmOverlay, self._environ
            )
        except NodeOverlayNotFoundError:
            return self._event(
                request,
                "failed",
                f"the alarm overlay {overlay.alarm_overlay_id} could not be read",
            )
        try:
            verdicts = self._source.read(now)
        except NodeOverlayNotFoundError as exc:
            return self._event(
                request, "failed", f"the lab verdict source could not be bound: {exc}"
            )
        if verdicts is None:
            return self._event(
                request, "failed", "no lab verdict source is bound in the runtime"
            )
        servers, server_count = self._model_server_verdicts(now)
        alarm = self._alarm
        if alarm is None:
            alarm = HandlerLabStateAlarm()
        result = alarm.handle(
            ModelLabStateAlarmRequest(
                now=now,
                verdicts=verdicts + servers,
                state=self._state,
                overlay=alarm_overlay,
            )
        )
        self._state = result.state
        detail = (
            f"raised={len(result.raised)} escalated={len(result.escalated)} "
            f"cleared={len(result.cleared)} undelivered={len(result.undelivered)} "
            f"model_servers={server_count}"
        )
        unbound = getattr(self._source, "unbound_kinds", ())
        if unbound:
            detail += f" read={len(verdicts)} unbound={','.join(unbound)}"
        return self._event(request, "completed", detail)


__all__: list[str] = ["HandlerLabStateAlarmScheduled", "UnboundLabVerdictSource"]
