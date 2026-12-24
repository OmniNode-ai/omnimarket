# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cluster calls the lease makes. There is no delete call here, by design."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

import httpx

_GROUPS = {
    "deployments": "/apis/apps/v1",
    "statefulsets": "/apis/apps/v1",
    "replicasets": "/apis/apps/v1",
    "cronjobs": "/apis/batch/v1",
    "jobs": "/apis/batch/v1",
    "persistentvolumeclaims": "/api/v1",
}
_MERGE_PATCH = {"Content-Type": "application/merge-patch+json"}


class KubeUnreadableError(RuntimeError):
    """A cluster call that did not answer. It is never read as an empty answer."""


class ProtocolLabCopyKube(Protocol):
    """What the handler reads and writes."""

    def namespaces(self) -> list[dict[str, Any]]: ...

    def items(self, namespace: str, plural: str) -> list[dict[str, Any]]: ...

    def persistent_volume(self, name: str) -> dict[str, Any]: ...

    def deployment_log(
        self, namespace: str, deployment: str, since_seconds: int
    ) -> str: ...

    def scale(self, namespace: str, plural: str, name: str, replicas: int) -> None: ...

    def suspend(self, namespace: str, name: str, suspended: bool) -> None: ...

    def annotate(self, namespace: str, values: dict[str, str | None]) -> None: ...


class KubeApi:
    """The Kubernetes REST API over one authenticated client."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, object] | None = None,
    ) -> httpx.Response:
        try:
            response = self._client.request(
                method,
                path,
                params=dict(params or {}),
                json=body,
                headers=_MERGE_PATCH if method == "PATCH" else None,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KubeUnreadableError(
                f"{method} {path}: {type(exc).__name__}"
            ) from None
        return response

    def _list(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> list[dict[str, Any]]:
        items = self._call("GET", path, params=params).json().get("items")
        if not isinstance(items, list):
            raise KubeUnreadableError(f"GET {path}: the answer is not a list")
        return items

    def namespaces(self) -> list[dict[str, Any]]:
        return self._list("/api/v1/namespaces")

    def items(self, namespace: str, plural: str) -> list[dict[str, Any]]:
        return self._list(f"{_GROUPS[plural]}/namespaces/{namespace}/{plural}")

    def persistent_volume(self, name: str) -> dict[str, Any]:
        answer: dict[str, Any] = self._call(
            "GET", f"/api/v1/persistentvolumes/{name}"
        ).json()
        return answer

    def deployment_log(
        self, namespace: str, deployment: str, since_seconds: int
    ) -> str:
        """The log of every running pod of the deployment, with timestamps."""
        base = f"/apis/apps/v1/namespaces/{namespace}/deployments/{deployment}"
        labels = self._call("GET", base).json()["spec"]["selector"]["matchLabels"]
        pods = self._list(
            f"/api/v1/namespaces/{namespace}/pods",
            {"labelSelector": ",".join(f"{k}={v}" for k, v in labels.items())},
        )
        running = [p for p in pods if p.get("status", {}).get("phase") == "Running"]
        if not running:
            raise KubeUnreadableError(f"{namespace}/{deployment}: no running pod")
        return "\n".join(
            self._call(
                "GET",
                f"/api/v1/namespaces/{namespace}/pods/{pod['metadata']['name']}/log",
                params={
                    "container": pod["spec"]["containers"][0]["name"],
                    "sinceSeconds": str(since_seconds),
                    "timestamps": "true",
                },
            ).text
            for pod in running
        )

    def scale(self, namespace: str, plural: str, name: str, replicas: int) -> None:
        self._call(
            "PATCH",
            f"/apis/apps/v1/namespaces/{namespace}/{plural}/{name}/scale",
            body={"spec": {"replicas": replicas}},
        )

    def suspend(self, namespace: str, name: str, suspended: bool) -> None:
        self._call(
            "PATCH",
            f"/apis/batch/v1/namespaces/{namespace}/cronjobs/{name}",
            body={"spec": {"suspend": suspended}},
        )

    def annotate(self, namespace: str, values: dict[str, str | None]) -> None:
        self._call(
            "PATCH",
            f"/api/v1/namespaces/{namespace}",
            body={"metadata": {"annotations": values}},
        )
