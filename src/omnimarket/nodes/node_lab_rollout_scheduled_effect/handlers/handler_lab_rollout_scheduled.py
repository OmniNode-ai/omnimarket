# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab Kubernetes rollout on the runtime's schedule (OMN-27589).

Shape of HandlerBusLoginExposureScheduled: handle takes the runtime tick. A tick inside the settings' interval returns
nothing; the tick that is due reads the registry tags and the running images through the ports, asks the shared
rollout decision, applies the one roll it returns, checks sign-in and answer, rolls back when the check fails, and
writes one STATUS row (from-tag, to-tag, verdict). Unbound settings (cadence, namespace and maximum age, from the settings store) log once and return nothing; an unbound port,
an unreadable source, a failed roll or an alarm is a failed run event that names it, never a silent skip.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.lab_rollout_decision import decide_lab_rollout
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelLabRolloutDecisionRequest,
    ModelRoll,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutConfigError,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelLabRolloutSettings,
    ModelRolloutStatusRow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
)

NODE_NAME = "node_lab_rollout_scheduled_effect"


class HandlerLabRolloutScheduled:
    """Gate on the schedule, run one rollout, return the run event."""

    def __init__(
        self,
        *,
        settings: ModelLabRolloutSettings | None = None,
        ports: LabRolloutPorts | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ports = ports
        self._settings = settings
        self._gate = (
            ScheduleGate(NODE_NAME, declaration=settings)
            if settings is not None
            else None
        )
        self._clock = clock
        self._noted = False

    def _unbound_note(self) -> None:
        """Log once that the settings are not bound: with no cadence the node cannot fire a run event."""
        if not self._noted:
            self._noted = True
            logging.getLogger(__name__).error(
                "%s: the rollout settings are not bound; no run will fire", NODE_NAME
            )

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        assert self._gate is not None
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    def _row(
        self,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        verdict: EnumRolloutVerdict,
        detail: str,
    ) -> ModelRolloutStatusRow:
        return ModelRolloutStatusRow(
            namespace=overlay.namespace,
            from_tag=roll.from_tag,
            to_tag=roll.to_tag,
            verdict=verdict,
            at=self._clock(),
            detail=detail,
        )

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        overlay = self._settings
        if overlay is None or self._gate is None:
            self._unbound_note()
            return None
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        ports = self._ports
        if ports is None:
            return self._event(
                request, "failed", "the rollout ports are not bound: nothing was read"
            )
        try:
            tags = ports.registry.read_tags()
        except Exception as exc:
            return self._failed_read(
                request, overlay, "registry", type(exc).__name__, now
            )
        try:
            images = ports.workloads.read_images(overlay.namespace)
        except Exception as exc:
            return self._failed_read(
                request, overlay, "workloads", type(exc).__name__, now
            )
        decision = decide_lab_rollout(
            ModelLabRolloutDecisionRequest(
                registry_tags=tags,
                workload_images=images,
                now=now,
                namespace=overlay.namespace,
                max_age_hours=overlay.max_age_hours,
            )
        )
        roll = decision.roll
        if roll is None:
            if decision.alarms:
                return self._event(
                    request,
                    "failed",
                    f"no roll; alarms={len(decision.alarms)} newest={decision.newest_tag}",
                )
            return self._event(
                request, "completed", f"no roll; newest={decision.newest_tag}"
            )
        try:
            ports.applier.apply(roll)
        except Exception as exc:
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.FAILED,
                f"the roll was refused: {type(exc).__name__}{self._named(exc)}",
            )
        try:
            check = ports.check.check(overlay.namespace)
        except Exception as exc:
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.ROLLED_BACK,
                f"the check could not run: {type(exc).__name__}",
            )
        if not (check.signin_ok and check.answer_ok):
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.ROLLED_BACK,
                f"check failed: signin_ok={check.signin_ok} answer_ok={check.answer_ok}",
            )
        detail = f"rolled {roll.from_tag} -> {roll.to_tag}"
        try:
            ports.status.write(
                self._row(overlay, roll, EnumRolloutVerdict.ROLLED, detail)
            )
        except Exception as exc:
            return self._event(
                request,
                "failed",
                f"{detail}; the STATUS row was not written: {type(exc).__name__}",
            )
        return self._event(request, "completed", detail)

    @staticmethod
    def _named(exc: Exception) -> str:
        """A config error's settings-store key name, or a command error's name, exit code and stderr tail.

        A config message carries a key name, never a value; a command message carries the command's own stderr
        only, already folded to one line with the tail bounded to 300 characters where the command error is built.
        """
        if isinstance(exc, LabRolloutCommandError):
            return f" ({exc})"
        if isinstance(exc, LabRolloutConfigError):
            return f" ({' '.join(str(exc).split())[:300]})"
        return ""

    def _failed_read(
        self,
        request: ModelRuntimeTick,
        overlay: ModelLabRolloutSettings,
        source: str,
        error: str,
        now: datetime,
    ) -> ModelScheduleRunEvent:
        detail = f"the {source} could not be read: {error}"
        wrote = self._write_unrolled(overlay, detail)
        return self._event(
            request, "failed", detail if wrote else f"{detail}; no STATUS row written"
        )

    def _write_unrolled(self, overlay: ModelLabRolloutSettings, detail: str) -> bool:
        assert self._ports is not None
        try:
            self._ports.status.write(
                ModelRolloutStatusRow(
                    namespace=overlay.namespace,
                    from_tag="unknown",
                    to_tag="unknown",
                    verdict=EnumRolloutVerdict.FAILED,
                    at=self._clock(),
                    detail=detail,
                )
            )
        except Exception:
            return False
        return True

    def _rolled_back(
        self,
        request: ModelRuntimeTick,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        verdict: EnumRolloutVerdict,
        cause: str,
    ) -> ModelScheduleRunEvent:
        assert self._ports is not None
        try:
            self._ports.applier.roll_back(roll)
            detail = f"{cause}; rolled back to {roll.from_tag}"
        except Exception as exc:
            verdict = EnumRolloutVerdict.FAILED
            detail = (
                f"{cause}; the rollback failed: {type(exc).__name__}{self._named(exc)}"
            )
        try:
            self._ports.status.write(self._row(overlay, roll, verdict, detail))
        except Exception as exc:
            detail += f"; the STATUS row was not written: {type(exc).__name__}"
        return self._event(request, "failed", detail)


__all__: list[str] = ["HandlerLabRolloutScheduled"]
