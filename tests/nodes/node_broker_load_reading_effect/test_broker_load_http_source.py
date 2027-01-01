# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The HTTP way of reading the broker's metrics: a real local page, its failures, and the overlay shape."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_broker_load_reading_effect.handlers.handler_broker_metrics_read import (
    HandlerBrokerMetricsRead,
    broker_metrics_container,
)
from omnimarket.nodes.node_broker_load_reading_effect.models.model_broker_load import (
    ModelBrokerLoadCommand,
    ModelBrokerLoadResult,
)
from omnimarket.nodes.node_broker_load_reading_effect.overlay import (
    ModelBrokerHttpMetricsSource,
    ModelBrokerLoadOverlay,
    ModelBrokerMetricsSource,
)
from omnimarket.nodes.node_broker_load_reading_effect.protocols import (
    BrokerMetricsError,
)
from omnimarket.nodes.node_broker_load_reading_effect.runtime_broker_load import (
    build_handler,
)
from tests.nodes.node_broker_load_reading_effect.broker_load_support import (
    EXAMPLE,
    FIXTURE,
)

pytestmark = pytest.mark.unit


def _overlay(source: dict[str, object]) -> ModelBrokerLoadOverlay:
    data: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["metrics_source"] = source
    return ModelBrokerLoadOverlay.model_validate(data)


def _read(url: str) -> ModelBrokerLoadResult:
    overlay = _overlay({"metrics_url": url, "read_timeout_seconds": 5})
    handler, _host = build_handler(
        overlay, {"EXAMPLE_HOST_NAME": "example-host"}, write=False
    )
    return handler.handle(ModelBrokerLoadCommand(correlation_id="t", write=False))


class _MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = self.server
        assert isinstance(server, _LocalMetricsServer)
        body = server.body
        self.send_response(server.status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return None


class _LocalMetricsServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _MetricsHandler)
        self.status: int = 200
        self.body: bytes = b""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/public_metrics"


@pytest.fixture
def metrics_server() -> Iterator[_LocalMetricsServer]:
    server = _LocalMetricsServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_page_with_the_fixture_reads_not_working_without_ssh(
    metrics_server: _LocalMetricsServer,
) -> None:
    metrics_server.status = 200
    metrics_server.body = FIXTURE.read_bytes()
    result = _read(metrics_server.url)
    assert result.metrics is not None
    assert result.metrics.partitions == 2894
    assert result.verdict.value == "NOT_WORKING"
    assert result.reasons == ("partitions-per-shard-2894-over-1000",)


def test_http_page_503_reads_unknown(metrics_server: _LocalMetricsServer) -> None:
    metrics_server.status = 503
    metrics_server.body = b"unavailable"
    result = _read(metrics_server.url)
    assert result.verdict.value == "UNKNOWN"
    assert result.metrics is None
    assert result.reasons == ("metrics-unreadable-metrics-read-http-503",)


def test_http_redirect_is_never_followed(metrics_server: _LocalMetricsServer) -> None:
    metrics_server.status = 302
    metrics_server.body = b""
    result = _read(metrics_server.url)
    assert result.verdict.value == "UNKNOWN"
    assert result.reasons == ("metrics-unreadable-metrics-read-http-302",)


def test_http_page_without_the_counts_reads_unknown(
    metrics_server: _LocalMetricsServer,
) -> None:
    metrics_server.status = 200
    metrics_server.body = b"nothing useful"
    result = _read(metrics_server.url)
    assert result.verdict.value == "UNKNOWN"
    assert result.reasons == ("metrics-unreadable-metrics-lack-cluster-counts",)


def test_http_page_with_no_server_reads_unknown_without_the_address() -> None:
    server = _LocalMetricsServer()
    url = server.url
    server.server_close()
    result = _read(url)
    assert result.verdict.value == "UNKNOWN"
    assert "unreachable" in result.reasons[0]
    assert "127" not in result.reasons[0]


def test_http_timeout_names_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def _slow(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(httpx, "get", _slow)
    source = ModelBrokerHttpMetricsSource(
        metrics_url="http://127.0.0.1:9644/public_metrics", read_timeout_seconds=5
    )
    with pytest.raises(BrokerMetricsError, match="metrics-read-timeout"):
        HandlerBrokerMetricsRead(broker_metrics_container(source, {})).read()


@pytest.mark.parametrize(
    "source",
    [
        {"metrics_url": "http://127.0.0.1:9644/public_metrics"},
        {
            "metrics_url": "http://user@127.0.0.1:9644/public_metrics",
            "read_timeout_seconds": 5,
        },
        {
            "metrics_url": "http://127.0.0.1:9644/public_metrics?x=1",
            "read_timeout_seconds": 5,
        },
        {
            "metrics_url": "http://127.0.0.1:9644/public_metrics",
            "read_timeout_seconds": 5,
            "ssh_host_env": "EXAMPLE_BROKER_SSH_HOST",
        },
    ],
)
def test_http_source_refuses_bad_shapes(source: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _overlay(source)


@pytest.mark.parametrize("backend", ["inmemory", "kafka"])
def test_http_source_validates_for_each_consumer_backend(backend: str) -> None:
    data: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["metrics_source"] = {
        "metrics_url": "http://127.0.0.1:9644/public_metrics",
        "read_timeout_seconds": 5,
    }
    data["consumer"]["backend"] = backend
    overlay = ModelBrokerLoadOverlay.model_validate(data)
    assert isinstance(overlay.metrics_source, ModelBrokerHttpMetricsSource)


def test_unchanged_example_still_uses_ssh_and_requires_its_variable() -> None:
    overlay = ModelBrokerLoadOverlay.model_validate(
        yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    )
    assert isinstance(overlay.metrics_source, ModelBrokerMetricsSource)
    with pytest.raises(ValueError, match="EXAMPLE_BROKER_SSH_HOST"):
        build_handler(overlay, {"EXAMPLE_HOST_NAME": "example-host"}, write=False)


def test_contract_names_the_metrics_handler() -> None:
    contract = yaml.safe_load(
        EXAMPLE.with_name("contract.yaml").read_text(encoding="utf-8")
    )
    handlers = contract["handler_routing"]["handlers"]
    assert any(
        entry["handler"]["module"] == HandlerBrokerMetricsRead.__module__
        and entry["handler"]["name"] == HandlerBrokerMetricsRead.__name__
        for entry in handlers
    )
