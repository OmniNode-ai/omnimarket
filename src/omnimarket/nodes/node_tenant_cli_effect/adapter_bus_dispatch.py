# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus caller of the ``onex tenant`` commands: omnibase_core's public ``publish_and_poll`` on the declared lane.

The broker is the one the target node's own overlay declares (``event_bus``), resolved the way every other bus caller
of a node resolves it; no flag or environment variable names a broker. The bus is the only thing this command line opens.
"""

from __future__ import annotations

from omnibase_core.cli.cli_run_node import publish_and_poll
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.bus_binding.node_broker import (
    NodeBrokerResolutionError,
    resolve_dialable_broker,
)
from omnimarket.handlers.operating_limits import read_limits
from omnimarket.models.model_operating_limits import ModelCommandTimeoutSeconds
from omnimarket.nodes.node_tenant_cli_effect.ports.protocol_tenant_cli import (
    TenantBusUnavailableError,
)


def default_wait_seconds() -> int:
    """Read this command's wait from the settings store."""
    return read_limits("tenant_command_limits", ModelCommandTimeoutSeconds).timeout_s


_TOPIC_METADATA_PREFIX = "Kafka topic metadata unavailable for "


def _onex_error_text(exc: ModelOnexError) -> str:
    """The text of a bus error: the topic when the broker would not describe it, else only the exception type.

    A topic that is missing or whose DESCRIBE grant the login lacks answers with the same metadata error; naming the topic
    lets the reader check both. Other messages can carry the broker address, so they stay reduced to the type name.
    """
    message = str(getattr(exc, "message", ""))
    if message.startswith(_TOPIC_METADATA_PREFIX):
        topic = message[len(_TOPIC_METADATA_PREFIX) :].strip()
        return (
            f"the bus could not be used: topic {topic} is not visible to this login "
            "(it does not exist on the broker, or the login holds no DESCRIBE grant on it)"
        )
    return f"the bus could not be used: {type(exc).__name__}"


class BusTenantDispatch:
    """One command per call on the lane the target node's overlay declares."""

    def __init__(self, *, wait_seconds: int | None = None) -> None:
        self._wait_seconds = (
            default_wait_seconds() if wait_seconds is None else wait_seconds
        )

    def lane(self, node_id: str) -> str | None:
        try:
            return resolve_dialable_broker(node_id).lane
        except NodeBrokerResolutionError:
            return None

    def dispatch(
        self,
        *,
        node_id: str,
        command_topic: str,
        response_topic: str,
        payload: dict[str, object],
        correlation_in_payload: bool,
    ) -> dict[str, object] | None:
        try:
            broker = resolve_dialable_broker(node_id)
            response = publish_and_poll(
                node_id=node_id,
                payload=payload,
                timeout=self._wait_seconds,
                bootstrap_servers=broker.bootstrap_servers or "",
                command_topic=command_topic,
                response_topic=response_topic,
                inject_payload_correlation_id=correlation_in_payload,
                client_security=broker.client_security(),
            )
        except (NodeBrokerResolutionError, LabRunBusError) as exc:
            raise TenantBusUnavailableError(str(exc)) from None
        except ModelOnexError as exc:
            raise TenantBusUnavailableError(_onex_error_text(exc)) from None
        except OSError as exc:
            raise TenantBusUnavailableError(
                f"the bus could not be used: {type(exc).__name__}"
            ) from None
        if response is None:
            return None
        body = response.get("payload", response)
        return body if isinstance(body, dict) else None


__all__: list[str] = ["BusTenantDispatch", "default_wait_seconds"]
