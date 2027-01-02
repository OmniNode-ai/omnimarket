# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builds the lab rollout handler with its five ports bound from the settings store (OMN-27589)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.alarm_owner_ask import AlarmOwners
from omnimarket.nodes.node_alarm_owner_responder_compute.handlers.handler_alarm_owner_responder import (
    HandlerAlarmOwnerResponder,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    CronJobPinReader,
    DeclaredApplier,
    DeclaredCheck,
    DeclaredStatusWriter,
    FactoryImageReader,
    ImageTagReader,
    LabRolloutContext,
    ProtocolCommandRunner,
    ProtocolLabSettingsReader,
    WorkloadReader,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_merged_lag import (
    GitMergedHistory,
    ImageCommitReader,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_failed_roll_alarm import (
    OWNER_CONDITION,
    HandlerFailedRollAlarm,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_factory_job_follow import (
    HandlerLabFactoryJobFollow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_roll_gate import (
    HandlerLabRollGate,
    scheduled_roll,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_record_proven_build import (
    HandlerRecordProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_record_writer_move import (
    HandlerRecordWriterMove,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_schema_backup_gate import (
    HandlerSchemaBackupGate,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelLabRolloutSettings,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
    ProtocolBranchPin,
    ProtocolFailedRollAlarmState,
    ProtocolPinAlarmHold,
    ProtocolProvenBuild,
    ProtocolRollHold,
    ProtocolRollWait,
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    assert isinstance(loaded, dict)
    return loaded


def load_lab_rollout_keys() -> dict[str, str]:
    """The settings-store key name of every logical value, as the node contract declares them."""
    block = _contract()["settings_store"]
    return {str(name): str(key) for name, key in block.items()}


def _config_block(name: str) -> dict[str, Any]:
    """One mapping of the contract's ``config``."""
    block: dict[str, Any] = _contract()["config"][name]
    return block


def load_lab_alarm_channel_settings() -> tuple[str, int]:
    """The contract's ``config.lab_rollout_alarm`` block: the alert library under the registry root and the send bound."""
    block = _config_block("lab_rollout_alarm")
    return str(block["alert_channel_library"]), int(block["send_timeout_seconds"])


def load_lab_alarm_owner_bounds() -> tuple[float, float]:
    """The contract's ``config.lab_rollout_alarm`` owner bounds: required after, redispatch after (hours)."""
    block = _config_block("lab_rollout_alarm")
    return (
        float(block["owner_required_after_hours"]),
        float(block["redispatch_after_hours"]),
    )


def load_lab_branch_deploy_settings() -> dict[str, Any]:
    """The contract's ``config.lab_branch_deploy`` block: the branch build recipe, the hold and its bounds."""
    return _config_block("lab_branch_deploy")


def create_record_proven_handler(
    *,
    reader: ProtocolLabSettingsReader,
    runner: ProtocolCommandRunner,
    proven: ProtocolProvenBuild,
    clock: Callable[[], datetime] | None = None,
) -> HandlerRecordProvenBuild | None:
    """The hand-record handler over the same reads and check a roll uses, or ``None`` with no namespace bound."""
    keys = load_lab_rollout_keys()
    namespace = (reader.read(keys["namespace"]) or "").strip()
    if not namespace:
        return None
    ctx = LabRolloutContext(reader, keys, runner)
    return HandlerRecordProvenBuild(
        namespace=namespace,
        registry=ImageTagReader(ctx),
        workloads=WorkloadReader(ctx),
        check=DeclaredCheck(ctx),
        proven=proven,
        clock=clock or (lambda: datetime.now(UTC)),
    )


def create_handler(
    *,
    reader: ProtocolLabSettingsReader,
    runner: ProtocolCommandRunner,
    clock: Callable[[], datetime] | None = None,
    hold: ProtocolRollHold | None = None,
    pin: ProtocolBranchPin | None = None,
    proven: ProtocolProvenBuild | None = None,
    follows: ProtocolProvenBuild | None = None,
    pin_alarm: ProtocolPinAlarmHold | None = None,
    registry_root: Path | None = None,
    lag_alarm: ProtocolPinAlarmHold | None = None,
    runtime_lag_alarm: ProtocolPinAlarmHold | None = None,
    alarm_state: ProtocolFailedRollAlarmState | None = None,
    alarm_send: Callable[[str], str] | None = None,
    alarm_gate_file: Path | None = None,
    alarm_owner_row: Callable[[str, uuid.UUID], tuple[bool, str]] | None = None,
    wait: ProtocolRollWait | None = None,
    backup_alarm: ProtocolPinAlarmHold | None = None,
    records: Path | None = None,
) -> HandlerLabRolloutScheduled:
    """The handler with all five ports and its settings read from the store.

    An unset namespace key leaves the settings unbound, which the handler logs; every other unset key is a failed
    run event that names it when its port is first used.
    """
    keys = load_lab_rollout_keys()
    ctx = LabRolloutContext(reader, keys, runner)
    tags = ImageTagReader(ctx)
    # A state directory for the records makes this the scheduled roll: member holds, the gate and the record writer.
    scheduled = None
    if records is not None:
        declared = _config_block("lab_roll_gate")
        scheduled = scheduled_roll(
            reader=reader,
            keys=keys,
            runner=runner,
            tags=tags,
            records=records,
            declared=declared,
            gate=HandlerLabRollGate,
            writer=lambda holds: HandlerRecordWriterMove(
                ctx=ctx, tags=tags, declared=declared, holds=holds
            ),
        )
    workloads = WorkloadReader(ctx) if scheduled is None else scheduled.workloads
    factory = _config_block("lab_factory_image")
    lag = _config_block("lab_merged_lag")
    history = (
        None
        if registry_root is None
        else GitMergedHistory(
            ctx, registry_root / str(lag["clone_name"]), str(lag["ref"])
        )
    )
    status = DeclaredStatusWriter(ctx)
    owner_required, redispatch = load_lab_alarm_owner_bounds()
    responder = HandlerAlarmOwnerResponder()
    repeat = ctx.optional("alarm_repeat_minutes")
    alarm = (
        HandlerFailedRollAlarm(
            state=alarm_state,
            send=alarm_send,
            status=status,
            gate_state_file=alarm_gate_file,
            owner_row=alarm_owner_row,
            owners=AlarmOwners(
                responder=responder,
                conditions=frozenset({OWNER_CONDITION}),
                owner_required_after_hours=owner_required,
                redispatch_after_hours=redispatch,
            ),
            repeat_interval_minutes=int(repeat) if repeat else None,
        )
        if alarm_state is not None
        and alarm_send is not None
        and alarm_gate_file is not None
        else None
    )
    ports = LabRolloutPorts(
        registry=tags,
        workloads=workloads,
        applier=DeclaredApplier(ctx, tags, workloads)
        if scheduled is None
        else scheduled.applier,
        check=DeclaredCheck(ctx),
        status=status,
        hold=hold,
        pin=pin,
        proven=proven,
        follows=follows,
        pins=CronJobPinReader(ctx),
        factory=FactoryImageReader(
            ctx,
            tags,
            repository_name=factory["repository_name"],
            apply_namespaces=tuple(factory["apply_namespaces"]),
        ),
        pin_alarm=pin_alarm,
        image_commits=None if history is None else ImageCommitReader(ctx),
        history=history,
        lag_alarm=lag_alarm,
        runtime_lag_alarm=runtime_lag_alarm,
        alarm=alarm,
        wait=wait,
        backup_gate=HandlerSchemaBackupGate(ctx=ctx, registry_root=registry_root),
        backup_alarm=backup_alarm,
        scheduled=scheduled,
        factory_jobs=HandlerLabFactoryJobFollow(ctx=ctx),
    )
    namespace = reader.read(keys["namespace"])
    defaults = dict(_config_block("lab_rollout"))
    # The settings store overrides the contract's watched namespaces and maximum age.
    watched = ctx.optional("pin_namespaces")
    if watched:
        defaults["pin_namespaces"] = [
            part.strip() for part in watched.split(",") if part.strip()
        ]
    elif follows is not None:
        # The factory namespaces are the followed rollout's to watch; this one's login ends at its own namespace.
        defaults["pin_namespaces"] = []
    max_age = ctx.optional("max_age_hours")
    if max_age:
        defaults["max_age_hours"] = int(max_age)
    merged_max_age = ctx.optional("merged_max_age_hours")
    if merged_max_age:
        defaults["merged_not_running_max_age_hours"] = int(merged_max_age)
    runtime_max_age = ctx.optional("runtime_merged_max_age_hours")
    if runtime_max_age:
        defaults["runtime_merged_not_running_max_age_hours"] = int(runtime_max_age)
    settings = (
        ModelLabRolloutSettings(namespace=namespace.strip(), **defaults)
        if namespace and namespace.strip()
        else None
    )
    return HandlerLabRolloutScheduled(
        settings=settings, ports=ports, clock=clock or (lambda: datetime.now(UTC))
    )


__all__: list[str] = [
    "create_handler",
    "create_record_proven_handler",
    "load_lab_alarm_channel_settings",
    "load_lab_branch_deploy_settings",
    "load_lab_rollout_keys",
]
