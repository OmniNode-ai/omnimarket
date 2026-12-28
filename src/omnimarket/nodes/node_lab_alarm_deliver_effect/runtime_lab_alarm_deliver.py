# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builds the delivery handler on the overlay's backend (the caller is node_lab_alarm's runtime)."""

from __future__ import annotations

import os
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.config.state_root import (
    OnexStateRootUnconfiguredError,
    resolve_onex_state_root,
)
from omnimarket.handlers.alarm_post_policy import run_ticket_command
from omnimarket.handlers.alarm_post_policy_source import PostPolicySource
from omnimarket.handlers.state_path import (
    resolve_state_path,
    resolve_state_path_under,
)
from omnimarket.models.alarm_post_policy import ModelPostDecision
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
    InMemoryFiveWhysStarter,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.owner_adapters import (
    delivery_alarm_owners,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.policy_gated_channel import (
    PolicyGatedChannel,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    BusLedger,
    BusLedgerReader,
    ChannelFromSlackApi,
    CommandFiveWhysStarter,
    FileDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
    ModelPlacementOutageSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.placement_outage import (
    PlacementOutageEpisodes,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolAlarmChannel,
    ProtocolDeliveryStateStore,
    ProtocolFiveWhysStarter,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import (
    InMemoryEventSink,
    build_point_read,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import (
    load_overlay as load_reader_overlay,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _inmemory(
    overlay: ModelDeliveryOverlay, clock: Callable[[], datetime]
) -> HandlerLabAlarmDeliver:
    return HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=InMemoryAlarmChannel(),
        ledger=InMemoryAlarmLedger(),
        state=InMemoryDeliveryState(),
        clock=clock,
        placement_outage=_placement_outage(
            overlay, InMemoryDeliveryState(), lambda _: InMemoryFiveWhysStarter()
        ),
        owners=delivery_alarm_owners(),
    )


def _gated(
    channel: ProtocolAlarmChannel,
    overlay: ModelDeliveryOverlay,
    clock: Callable[[], datetime],
) -> ProtocolAlarmChannel:
    """The channel behind the overlay's post policy; ungated when the overlay declares none."""
    if not overlay.post_policy_state_path:
        if overlay.post_policy is not None:
            raise ValueError("post_policy is declared with no post_policy_state_path")
        return channel
    # The policy is a runtime setting read from the settings store; the overlay's post_policy is the bootstrap default.
    source = PostPolicySource(overlay.post_policy)
    return PolicyGatedChannel(
        inner=channel,
        policy=source.current,
        state=FileDeliveryState(
            resolve_state_path(
                overlay.post_policy_state_path,
                purpose="node_lab_alarm_deliver_effect post policy state",
            )
        ),
        clock=clock,
        reading=_log_reading,
        ticket=lambda policy, decision: run_ticket_command(
            policy.ticket_command, decision
        ),
    )


def _log_reading(decision: ModelPostDecision, text: str) -> None:
    """The reading of a message that did not post, kept on stderr for the runtime's log shipper."""
    sys.stderr.write(
        f"alarm-reading kind={decision.kind} key={decision.key} reason={decision.reason}\n"
    )


def _state_path(overlay: ModelDeliveryOverlay) -> Path:
    return resolve_state_path(
        overlay.state_path, purpose="node_lab_alarm_deliver_effect state"
    )


def _runtime(
    overlay: ModelDeliveryOverlay, clock: Callable[[], datetime]
) -> HandlerLabAlarmDeliver:
    return HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=_gated(
            ChannelFromSlackApi(overlay.channel.timeout_seconds),
            overlay,
            clock,
        ),
        ledger=BusLedger(
            overlay.ledger.bus_lane,
            Path(overlay.ledger.workspace_root),
            overlay.ledger.lane,
            overlay.ledger.timeout_seconds,
            socket.gethostname().split(".", 1)[0],
        ),
        owners=delivery_alarm_owners(),
        state=FileDeliveryState(_state_path(overlay)),
        clock=clock,
        ledger_reader=_ledger_reader(overlay),
        placement_outage=_placement_outage(
            overlay,
            # Its own file: the delivery rewrites its state file with its own keys only.
            FileDeliveryState(
                _state_path(overlay).with_name("placement-outage-state.json")
            ),
            lambda settings: CommandFiveWhysStarter(
                settings.five_whys_command,
                _state_path(overlay).parent / "five-whys",
                settings.five_whys_timeout_seconds,
            ),
        ),
    )


def _placement_outage(
    overlay: ModelDeliveryOverlay,
    state: ProtocolDeliveryStateStore,
    five_whys: Callable[[ModelPlacementOutageSettings], ProtocolFiveWhysStarter],
) -> PlacementOutageEpisodes | None:
    """The placement outage step over the backend's ports; None when the overlay declares no outage."""
    settings = overlay.placement_outage
    if settings is None:
        return None
    return PlacementOutageEpisodes(
        settings=settings,
        request_namespace=overlay.ledger.request_namespace,
        five_whys=five_whys(settings),
        state=state,
    )


def _ledger_reader(overlay: ModelDeliveryOverlay) -> BusLedgerReader | None:
    """The bus reader of the ledger's last dedupe window; None when the overlay names no reader."""
    name = overlay.ledger.dedupe_reader
    if not name:
        return None
    reader_overlay = load_reader_overlay()
    return BusLedgerReader(
        HandlerWorkLedgerReader(
            reader_overlay,
            build_point_read(reader_overlay.route, os.environ),
            InMemoryEventSink(),
        ),
        name,
    )


_BACKEND_BUILDERS: dict[
    str,
    Callable[[ModelDeliveryOverlay, Callable[[], datetime]], HandlerLabAlarmDeliver],
] = {"inmemory": _inmemory, "runtime": _runtime}


def _under(overlay: ModelDeliveryOverlay, state_root: Path) -> ModelDeliveryOverlay:
    """``overlay`` with its relative state paths under ``state_root``, when the process declares no state root."""
    try:
        resolve_onex_state_root(purpose="node_lab_alarm_deliver_effect state")
    except OnexStateRootUnconfiguredError:
        paths = {
            "state_path": overlay.state_path,
            "post_policy_state_path": overlay.post_policy_state_path,
        }
        return overlay.model_copy(
            update={
                key: str(resolve_state_path_under(state_root, value))
                for key, value in paths.items()
                if value
            }
        )
    return overlay


def build_handler(
    overlay: ModelDeliveryOverlay,
    *,
    clock: Callable[[], datetime] = _utc_now,
    state_root: Path | None = None,
) -> HandlerLabAlarmDeliver:
    """The delivery handler wired to the overlay's backend; ``state_root`` serves a caller with its own state directory."""
    if state_root is not None:
        overlay = _under(overlay, state_root)
    return _BACKEND_BUILDERS[overlay.backend](overlay, clock)


__all__ = ["build_handler"]
