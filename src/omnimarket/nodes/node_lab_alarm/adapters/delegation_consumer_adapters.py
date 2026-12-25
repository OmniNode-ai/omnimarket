# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the groups of one node on one topic, admin-only: never joins, commits or writes (OMN-27589)."""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

import yaml
from omnibase_core.event_bus.util_consumer_group import TOPIC_SCOPE_INFIX

from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import (
    lane_client_kwargs,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    ModelDelegationConsumerGroup,
    ModelDelegationConsumerLiveSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import DelegationGroupsUnreadableError

_CLIENT_KEYS = {
    "bootstrap_servers": "bootstrap.servers",
    "security_protocol": "security.protocol",
    "sasl_mechanism": "sasl.mechanism",
    "sasl_plain_username": "sasl.username",
    "sasl_plain_password": "sasl.password",
}


CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def load_settings(path: Traversable = CONTRACT) -> ModelDelegationConsumerLiveSettings:
    """The watched topic, its owning node and the read bounds from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelDelegationConsumerLiveSettings.model_validate(
        contract["delegation_consumer_live"]
    )


def lane_admin_config(lane: str, timeout_seconds: float) -> dict[str, str]:
    """The lane's admin client settings in librdkafka's key names."""
    kwargs = lane_client_kwargs(lane, int(timeout_seconds * 1000))
    return {
        key: ",".join(value) if isinstance(value, list | tuple) else str(value)
        for name, key in _CLIENT_KEYS.items()
        if (value := kwargs.get(name)) is not None
    }


def _admin_client(config: dict[str, str]) -> Any:
    from confluent_kafka.admin import AdminClient

    settings: dict[str, str | int | float | bool] = dict(config.items())
    return AdminClient(settings)


def _state_name(state: object) -> str:
    return str(getattr(state, "name", state)).rsplit(".", 1)[-1].upper()


class KafkaDelegationConsumerGroups:
    """List every group's state, then read the members of the owning node's groups on the topic."""

    def __init__(
        self,
        settings: ModelDelegationConsumerLiveSettings,
        *,
        client_config: Callable[[], dict[str, str]],
        admin_factory: Callable[[dict[str, str]], Any] = _admin_client,
    ) -> None:
        self._settings = settings
        self._client_config = client_config
        self._admin_factory = admin_factory

    def read(self) -> tuple[ModelDelegationConsumerGroup, ...]:
        try:
            return self._read()
        except DelegationGroupsUnreadableError:
            raise
        except Exception as exc:  # classify by type, never echo str(exc)
            raise DelegationGroupsUnreadableError(
                f"unreadable ({type(exc).__name__})"
            ) from None

    def _read(self) -> tuple[ModelDelegationConsumerGroup, ...]:
        timeout = self._settings.read_timeout_seconds
        admin = self._admin_factory(self._client_config())
        listing = admin.list_consumer_groups(request_timeout=timeout).result(
            timeout=timeout
        )
        if listing.errors:
            raise DelegationGroupsUnreadableError("the group listing is incomplete")
        if not listing.valid:
            # A broker with a running lane always holds groups; none means this login sees none.
            raise DelegationGroupsUnreadableError("the group listing is empty")
        suffix = f"{TOPIC_SCOPE_INFIX}{self._settings.topic}"
        owner = f".{self._settings.consumer_node}."
        wanted = sorted(
            g.group_id
            for g in listing.valid
            if g.group_id.endswith(suffix) and owner in g.group_id
        )
        readings: list[ModelDelegationConsumerGroup] = []
        for name in wanted:
            future = admin.describe_consumer_groups([name], request_timeout=timeout)
            described = future[name].result(timeout=timeout)
            readings.append(
                ModelDelegationConsumerGroup(
                    group=name,
                    state=_state_name(described.state),
                    members=len(described.members),
                )
            )
        return tuple(readings)


__all__ = [
    "KafkaDelegationConsumerGroups",
    "lane_admin_config",
    "load_settings",
    "load_topics",
]
