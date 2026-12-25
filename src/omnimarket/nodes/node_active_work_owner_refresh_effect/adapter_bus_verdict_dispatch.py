# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict command over the declared lane: omnibase_core's public ``publish_and_poll``.

The broker is the one the verdict node's own overlay declares; no flag or environment variable
names a broker. The topics are read from the verdict node's contract and the wait from this
node's contract.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import Any

import yaml
from omnibase_core.cli.cli_run_node import publish_and_poll

from omnimarket.handlers.bus_binding.node_broker import resolve_dialable_broker

_PACKAGE = "omnimarket.nodes.node_active_work_owner_refresh_effect"
VERDICT_NODE = "node_landing_pr_owner_verdict_compute"


def _contract(package: str) -> dict[str, Any]:
    text = files(package).joinpath("contract.yaml").read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


class AdapterBusVerdictDispatch:
    """One verdict command per call, answered by the verdict node's terminal event."""

    def __init__(
        self, *, publish: Callable[..., dict[str, Any] | None] = publish_and_poll
    ) -> None:
        self._publish = publish

    def request_verdict(self, payload: dict[str, object]) -> dict[str, object] | None:
        target = _contract(f"omnimarket.nodes.{VERDICT_NODE}")
        broker = resolve_dialable_broker(VERDICT_NODE)
        response = self._publish(
            node_id=VERDICT_NODE,
            payload=payload,
            timeout=max(
                1, int(_contract(_PACKAGE)["descriptor"]["timeout_ms"]) // 1000
            ),
            bootstrap_servers=broker.bootstrap_servers or "",
            command_topic=target["runtime_dispatch"]["command_topic"],
            response_topic=target["terminal_event"],
            client_security=broker.client_security(),
        )
        if response is None:
            return None
        body = response.get("payload", response)
        return body if isinstance(body, dict) else None


__all__ = ["AdapterBusVerdictDispatch"]
