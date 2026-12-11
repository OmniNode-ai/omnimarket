# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex tenant``: a topic the login may not describe is named in the bus_unavailable text, not reduced to ModelOnexError.

Measured on dev (2026-11-30): ``key mint`` answered ``the bus could not be used: ModelOnexError`` while the broker's real
answer was TOPIC_AUTHORIZATION_FAILED on the key node's topics, so five lanes read it as a broker outage.
"""

from __future__ import annotations

from typing import Any

import pytest
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.nodes.node_tenant_cli_effect import adapter_bus_dispatch
from omnimarket.nodes.node_tenant_cli_effect.ports.protocol_tenant_cli import (
    TenantBusUnavailableError,
)

_TOPIC = "onex.evt.omnimarket.tenant-api-key-register-completed.v1"


class _Broker:
    lane = "dev"
    bootstrap_servers = "broker.invalid:9092"

    def client_security(self) -> dict[str, str]:
        return {}


def _dispatch(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def _raise(**_: Any) -> None:
        raise error

    monkeypatch.setattr(
        adapter_bus_dispatch, "resolve_dialable_broker", lambda _node: _Broker()
    )
    monkeypatch.setattr(adapter_bus_dispatch, "publish_and_poll", _raise)
    adapter_bus_dispatch.BusTenantDispatch(wait_seconds=1).dispatch(
        node_id="node_tenant_api_key_effect",
        command_topic="onex.cmd.omnimarket.tenant-api-key-register-requested.v1",
        response_topic=_TOPIC,
        payload={},
        correlation_in_payload=True,
    )


def test_topic_metadata_error_names_the_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    error = ModelOnexError(
        error_code=EnumCoreErrorCode.RUNTIME_ERROR,
        message=f"Kafka topic metadata unavailable for {_TOPIC}",
    )
    with pytest.raises(TenantBusUnavailableError) as raised:
        _dispatch(monkeypatch, error)
    text = str(raised.value)
    assert _TOPIC in text
    assert "not visible to this login" in text


def test_unreachable_broker_text_stays_the_type_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A control: a message that may carry the broker address is still reduced to the exception type."""
    error = ModelOnexError(
        error_code=EnumCoreErrorCode.RUNTIME_ERROR,
        message="Kafka broker unreachable at 'broker.invalid:9092': boom",
    )
    with pytest.raises(TenantBusUnavailableError) as raised:
        _dispatch(monkeypatch, error)
    assert str(raised.value) == "the bus could not be used: ModelOnexError"
