# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the broker's metrics the way the overlay's metrics_source says."""

from __future__ import annotations

from collections.abc import Mapping

import httpx
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_broker_load_reading_effect.adapters.metrics_source import (
    SshBrokerMetrics,
    parse_public_metrics,
)
from omnimarket.nodes.node_broker_load_reading_effect.models.model_broker_load import (
    ModelBrokerMetrics,
)
from omnimarket.nodes.node_broker_load_reading_effect.models.model_broker_metrics_request import (
    ModelBrokerMetricsRequest,
)
from omnimarket.nodes.node_broker_load_reading_effect.overlay import (
    NODE_NAME,
    ModelBrokerHttpMetricsSource,
    ModelBrokerMetricsSource,
)
from omnimarket.nodes.node_broker_load_reading_effect.protocols import (
    BrokerMetricsError,
)

__all__ = ["HandlerBrokerMetricsRead", "broker_metrics_container"]


class HandlerBrokerMetricsRead:
    """Read the broker's counts the way the overlay's metrics_source says, over ssh or with one plain HTTP GET."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def read(self) -> ModelBrokerMetrics:
        request: ModelBrokerMetricsRequest = self._container.get_service(
            ModelBrokerMetricsRequest
        )
        return self.handle(request)

    def handle(self, request: ModelBrokerMetricsRequest) -> ModelBrokerMetrics:
        if isinstance(request.source, ModelBrokerMetricsSource):
            return SshBrokerMetrics(
                request.source, {request.source.ssh_host_env: request.ssh_host}
            ).read()
        try:
            answer = httpx.get(
                request.source.metrics_url,
                timeout=request.source.read_timeout_seconds,
                trust_env=False,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise BrokerMetricsError("metrics-read-timeout") from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise BrokerMetricsError(
                f"metrics-read-unreachable-{type(exc).__name__}"
            ) from None
        if answer.status_code != 200:
            raise BrokerMetricsError(f"metrics-read-http-{answer.status_code}")
        return parse_public_metrics(answer.text)


def broker_metrics_container(
    source: ModelBrokerMetricsSource | ModelBrokerHttpMetricsSource,
    environ: Mapping[str, str],
) -> ModelONEXContainer:
    """The container with the one request of this source registered; raises ``ValueError`` when the ssh host is not set."""
    container = ModelONEXContainer()
    ssh_host = ""
    if isinstance(source, ModelBrokerMetricsSource):
        ssh_host = environ.get(source.ssh_host_env, "").strip()
        if not ssh_host:
            raise ValueError(
                f"{source.ssh_host_env} is not set; the {NODE_NAME} overlay names it"
            )
    request = ModelBrokerMetricsRequest(source=source, ssh_host=ssh_host)
    run_coro_sync(
        container.service_registry.register_instance(ModelBrokerMetricsRequest, request)
    )
    return container
