# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builds the forward handler with its settings and three ports bound from the settings store (OMN-27769).

The structural settings (cadence, row types, lanes, the shape of the ledger and channel routes) are the contract's ``config`` block.
The instruction kind, the window, the lookback, the collaborator and the channel have no default anywhere: an unset one leaves the
settings unbound, which the handler logs once and answers by returning nothing, so nothing is sent. An unset command (the ledger read
or append command, the channel command) leaves the ports unbound, which is a failed run event that names the key.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from importlib import resources

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_collaborator_instruction_forward_effect.adapters.command_channel import (
    CommandCollaboratorChannel,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.handlers.handler_collaborator_instruction_forward import (
    NODE_NAME,
    HandlerCollaboratorInstructionForward,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_forward_overlay import (
    ModelCollaboratorForwardOverlay,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.protocols.protocol_collaborator_channel import (
    ChannelSendError,
    ForwardPorts,
    ProtocolSettingsReader,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
    build_row_source,
)

_REQUIRED = (
    "instruction_kind",
    "window_seconds",
    "lookback_seconds",
    "collaborator",
    "channel",
)


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text()
    )
    assert isinstance(loaded, dict)
    return loaded


def load_forward_keys() -> dict[str, str]:
    """The settings-store key name of every logical value, as the node contract declares them."""
    block = _contract()["settings_store"]
    assert isinstance(block, dict)
    return {str(name): str(key) for name, key in block.items()}


def _structural() -> dict[str, object]:
    config = _contract()["config"]
    assert isinstance(config, dict)
    block = config["collaborator_forward"]
    assert isinstance(block, dict)
    return {str(key): value for key, value in block.items()}


def _value(reader: ProtocolSettingsReader, key: str) -> str | None:
    text = reader.read(key)
    return text.strip() if text and text.strip() else None


def create_handler(
    *,
    reader: ProtocolSettingsReader,
    clock: Callable[[], datetime] | None = None,
) -> HandlerCollaboratorInstructionForward:
    """The handler with its settings and ports read from the store; an unset setting leaves the handler unbound."""
    keys = load_forward_keys()
    now = clock or (lambda: datetime.now(UTC))
    values = {name: _value(reader, keys[name]) for name in keys}
    structural = _structural()
    unbound = HandlerCollaboratorInstructionForward(
        settings=None, ports=None, ports_error="", clock=now
    )
    if any(values[name] is None for name in _REQUIRED):
        return unbound
    try:
        settings = ModelCollaboratorForwardOverlay.model_validate(
            {
                **structural,
                **{name: values[name] for name in _REQUIRED},
            }
        )
    except ValidationError:
        return unbound
    env = {
        settings.channel_route.command_env: values["channel_command"] or "",
        getattr(settings.ledger_read, "command_env", ""): values["ledger_read_command"]
        or "",
        settings.ledger_append.command_env: values["ledger_append_command"] or "",
        settings.ledger_append.host_env: values["ledger_host"] or "",
    }
    try:
        ports: ForwardPorts | None = ForwardPorts(
            source=build_row_source(settings.ledger_read, env),
            appender=build_appender(settings.ledger_append, settings.sent_lane, env),
            channel=CommandCollaboratorChannel(settings.channel_route, env),
        )
        error = ""
    except (LedgerRouteError, ChannelSendError) as exc:
        ports, error = None, str(exc)
    return HandlerCollaboratorInstructionForward(
        settings=settings, ports=ports, ports_error=error, clock=now
    )


__all__: list[str] = ["create_handler", "load_forward_keys"]
