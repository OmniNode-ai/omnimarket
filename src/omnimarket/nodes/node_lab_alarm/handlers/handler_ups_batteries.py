# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check each declared UPS and page the lab operator through the alarm router."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from importlib import resources

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_nut_low_battery import (
    ModelNutLowBatteryOverlay,
)
from omnimarket.nodes.node_lab_alarm.models.model_ups_batteries import (
    ModelUpsBatteriesCommand,
    ModelUpsBatteriesResult,
    ModelUpsBatteriesRule,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolLabHostTable,
)

CONDITION = "ups_batteries"
_UNREADABLE = "status unreadable"
_INVENTORY = "UPS inventory"


def load_rule() -> tuple[ModelUpsBatteriesRule, dict[str, str]]:
    contract = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return ModelUpsBatteriesRule.model_validate(document[CONDITION]), document["topics"]


def _reason(status: str) -> str:
    """NUT flags are unordered. Report the most urgent flag even during a transition."""
    lines = status.strip().splitlines()
    if len(lines) != 1:
        return _UNREADABLE
    flags = set(lines[0].split())
    for flag, reason in (
        ("FSD", "forced shutdown"),
        ("LB", "low battery"),
        ("OB", "on battery"),
    ):
        if flag in flags:
            return reason
    return "" if "OL" in flags else _UNREADABLE


class HandlerUpsBatteries:
    """Read each UPS even if another unit or its connection fails."""

    def __init__(
        self,
        *,
        rule: ModelUpsBatteriesRule,
        timeout_seconds: float,
        inventory: Callable[[], ModelNutLowBatteryOverlay] | None,
        table_source: Callable[[], ProtocolLabHostTable],
        run: Callable[[Sequence[str], float], subprocess.CompletedProcess[str]],
        delivery: Callable[[], ProtocolAlarmDelivery | None],
    ) -> None:
        self._rule = rule
        self._timeout = timeout_seconds
        self._inventory = inventory
        self._table = table_source
        self._run = run
        self._delivery = delivery

    def _read(self, target: str) -> str:
        if not target:
            return _UNREADABLE
        argv = [word.replace("{target}", target) for word in self._rule.status_command]
        try:
            result = self._run(argv, self._timeout)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return _UNREADABLE
        return _reason(result.stdout) if result.returncode == 0 else _UNREADABLE

    def handle(self, request: ModelUpsBatteriesCommand) -> ModelUpsBatteriesResult:
        try:
            names = (
                tuple(host.name for host in self._inventory().hosts)
                if self._inventory is not None
                else ()
            )
        except (OSError, ValueError, RuntimeError):
            # Report an unavailable inventory without exposing the store error.
            names = ()
        try:
            targets = (
                {row.name: row.target for row in self._table().hosts} if names else {}
            )
        except (OSError, ValueError, RuntimeError):
            # Retain each declared name when its target cannot be read.
            targets = {}

        alarms: list[ModelLabAlarm] = []
        cleared: list[str] = []
        recovered: list[str] = []
        if len(names) < self._rule.minimum_units:
            alarms.append(
                ModelLabAlarm(
                    condition=CONDITION,
                    subject=_INVENTORY,
                    detail=f"expected at least {self._rule.minimum_units} UPS units, read {len(names)}",
                )
            )
        else:
            cleared.append(_INVENTORY)

        for name in names:
            reason = self._read(targets.get(name, ""))
            # Separate episode keys let an escalation page immediately. An unreadable
            # sample cannot resolve a power failure. Only mains clears the whole unit.
            if not reason:
                recovered.append(f"{name}/")
                continue
            if reason != _UNREADABLE:
                cleared.append(f"{name}/{_UNREADABLE}")
            alarms.append(
                ModelLabAlarm(
                    condition=CONDITION,
                    subject=f"{name}/{reason}",
                    detail=f"UPS {name}: {reason}",
                )
            )

        reading = ModelLabAlarmDeliveryRequest(
            correlation_id=request.correlation_id,
            condition=CONDITION,
            outcome=EnumDeliveryCondition.ALARM if alarms else EnumDeliveryCondition.OK,
            alarms=tuple(alarms),
            evidence="; ".join(alarm.detail for alarm in alarms),
            cleared_subjects=tuple(cleared),
            cleared_scopes=tuple(recovered),
            write=request.write,
        )
        if not request.write:
            return ModelUpsBatteriesResult(reading=reading)
        try:
            delivery = self._delivery()
            if delivery is None:
                return ModelUpsBatteriesResult(
                    reading=reading, failure="delivery-unavailable:no-destination"
                )
            reply = delivery.handle(reading)
        except (ValueError, OSError) as exc:
            return ModelUpsBatteriesResult(
                reading=reading, failure=f"delivery-unavailable:{type(exc).__name__}"
            )
        return ModelUpsBatteriesResult(
            reading=reading,
            delivery=tuple(entry.line() for entry in reply.deliveries),
            failure=f"delivery-failed:{reply.failure}"
            if reply.outcome is EnumDeliveryOutcome.FAILED
            else "",
        )

    @classmethod
    def run_cli(
        cls,
        verb: str,
        *,
        overlay: ModelLabAlarmOverlay,
        inventory: Callable[[], ModelNutLowBatteryOverlay],
        table_source: Callable[[], ProtocolLabHostTable],
        run: Callable[[Sequence[str], float], subprocess.CompletedProcess[str]],
        delivery: Callable[[], ProtocolAlarmDelivery | None],
    ) -> int:
        """Run the UPS condition on the same schedule and delivery path as other lab alarms."""
        settings = overlay.ups_batteries
        if settings is None:
            sys.stderr.write(
                "LAB-ALARM-REFUSED ups_batteries: the overlay has no ups_batteries block\n"
            )
            return 1
        rule, topics = load_rule()
        runtime = overlay.bus.backend == "runtime"
        write = verb == "ups-batteries"
        handler = cls(
            rule=rule,
            timeout_seconds=settings.timeout_seconds,
            inventory=inventory if runtime else None,
            table_source=table_source,
            run=run,
            delivery=delivery,
        )
        cid = f"lab-alarm-ups-batteries-{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
        sys.stdout.write(
            f"EVENT topic={topics['ups_batteries_run_started']} correlation_id={cid}\n"
        )
        result = handler.handle(
            ModelUpsBatteriesCommand(correlation_id=cid, write=write)
        )
        reading = result.reading
        failed = bool(reading.alarms or result.failure)
        terminal = topics[
            "ups_batteries_run_failed" if failed else "ups_batteries_run_completed"
        ]
        sys.stdout.write(f"EVENT topic={terminal} correlation_id={cid}\n")
        sys.stdout.write(
            f"UPS-BATTERIES outcome={reading.outcome.value} alarms={len(reading.alarms)}\n"
        )
        for alarm in reading.alarms:
            sys.stdout.write(f"ALARM {alarm.detail}\n")
        for entry in result.delivery:
            sys.stdout.write(f"DELIVERY {entry}\n")
        if result.failure:
            sys.stderr.write(f"LAB-ALARM-UPS-BATTERIES failure={result.failure}\n")
        return 2 if failed else 0
