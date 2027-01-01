# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container-restarts condition read from pods alone, over the cluster API with a mounted token (OMN-24239).

A CronJob has no docker daemon and no kubectl: the block then declares no docker read, and the pods are listed
over HTTP. The server below is a real HTTP server, so the adapter is exercised as deployed, less the TLS.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_lab_alarm.adapters.restart_adapters import (
    InMemoryPodRestartReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_container_restarts import (
    HandlerContainerRestarts,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    EnumContainerRestartsFault,
    EnumContainerRestartsOutcome,
    ModelContainerRestartsCommand,
    ModelPodContainerRead,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelContainerRestartsSettings,
)

_API = {"url": "https://cluster.invalid", "token_path": "/nowhere/token"}


def _kubernetes(**reach: Any) -> dict[str, Any]:
    return {
        "namespaces": [{"namespace": "lab-a", "restart_bound": 5}],
        "timeout_seconds": 5,
        **(reach or {"cluster_api": _API}),
    }


def _pods_only() -> ModelContainerRestartsSettings:
    return ModelContainerRestartsSettings.model_validate(
        {"census_lane": "dev", "kubernetes": _kubernetes()}
    )


def _handle(
    restarts: int, fault: EnumContainerRestartsFault = EnumContainerRestartsFault.NONE
) -> Any:
    pods = InMemoryPodRestartReader()
    pods.pods["lab-a"] = (
        ModelPodContainerRead(pod="p-1", container="app", restarts=restarts),
    )
    handler = HandlerContainerRestarts(
        settings=_pods_only(), bounds=None, reader=None, pods=pods
    )
    return handler.handle(
        ModelContainerRestartsCommand(correlation_id="c", write=False, fault=fault)
    )


def test_pods_only_inside_the_bound_is_ok_with_no_docker_read() -> None:
    result = _handle(5)
    assert result.outcome is EnumContainerRestartsOutcome.OK
    assert result.reasons == ()


def test_pods_only_past_the_bound_is_an_alarm_naming_the_container() -> None:
    result = _handle(6)
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms[0].startswith("lab-a/p-1/app: ")


def test_pods_only_drill_alarms_without_reading() -> None:
    result = _handle(0, EnumContainerRestartsFault.RESTARTS_OVER_BOUND)
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms[0].startswith("lab-a/")
    assert "injected" in result.evidence


@pytest.mark.parametrize(
    "block",
    [
        {"census_lane": "dev"},
        {
            "census_lane": "dev",
            "docker_command": ["docker"],
            "kubernetes": _kubernetes(),
        },
        {
            "census_lane": "dev",
            "kubernetes": _kubernetes(cluster_api=_API, kubectl_command=["k"]),
        },
        {"census_lane": "dev", "kubernetes": {**_kubernetes(), "cluster_api": None}},
    ],
    ids=["nothing-to-read", "part-of-docker", "two-pod-readers", "no-pod-reader"],
)
def test_a_block_that_does_not_name_one_way_to_read_is_refused(
    block: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ModelContainerRestartsSettings.model_validate(block)


@pytest.fixture
def cluster() -> Iterator[tuple[str, dict[str, Any]]]:
    seen: dict[str, Any] = {"status": 200, "body": {"items": []}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen["path"] = self.path
            seen["authorization"] = self.headers.get("Authorization")
            self.send_response(seen["status"])
            self.end_headers()
            self.wfile.write(json.dumps(seen["body"]).encode())

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def _read(url: str, mounted: Path) -> Any:
    """One tick of the handler with no injected pod reader, as the runtime backend wires a cluster API."""
    settings = ModelContainerRestartsSettings.model_validate(
        {
            "census_lane": "dev",
            "kubernetes": _kubernetes(
                cluster_api={"url": url, "token_path": str(mounted)}
            ),
        }
    )
    handler = HandlerContainerRestarts(
        settings=settings, bounds=None, reader=None, pods=None
    )
    return handler.handle(
        ModelContainerRestartsCommand(correlation_id="c", write=False)
    )


def _mounted(tmp_path: Path) -> Path:
    mounted = tmp_path / "sa"
    mounted.write_text("t0\n", encoding="utf-8")
    return mounted


def test_cluster_api_read_lists_the_pods_of_the_namespace_with_the_credential(
    cluster: tuple[str, dict[str, Any]], tmp_path: Path
) -> None:
    url, seen = cluster
    status = {
        "name": "app",
        "restartCount": 2,
        "lastState": {"terminated": {"reason": "OOMKilled"}},
    }
    seen["body"] = {
        "items": [
            {"metadata": {"name": "p-1"}, "status": {"containerStatuses": [status]}}
        ]
    }
    result = _read(url, _mounted(tmp_path))
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms[0].startswith("lab-a/p-1/app: ")
    assert seen["path"] == "/api/v1/namespaces/lab-a/pods"
    assert seen["authorization"] == "Bearer t0"


@pytest.mark.parametrize(
    ("status", "body"),
    [(403, {}), (200, {"items": []}), (200, {"kind": "Status"})],
    ids=["refused", "no-container", "not-a-pod-list"],
)
def test_cluster_api_read_never_reads_a_failed_answer_as_healthy(
    cluster: tuple[str, dict[str, Any]], tmp_path: Path, status: int, body: object
) -> None:
    url, seen = cluster
    seen.update(status=status, body=body)
    result = _read(url, _mounted(tmp_path))
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("unreadable:lab-a",)


def test_cluster_api_read_names_an_unreadable_credential(tmp_path: Path) -> None:
    result = _read("http://127.0.0.1:1", tmp_path / "absent")
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
