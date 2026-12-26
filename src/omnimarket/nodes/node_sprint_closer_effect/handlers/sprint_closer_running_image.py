# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The labels of the image the ready runtime pod runs (OMN-28339).

The cluster names the image by digest; the registry holds its labels. Anything that cannot
be read, no ready pod, or ready pods running different images, is ``None``.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Mapping
from typing import Any

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.handlers.lab_dev_build_reads import (
    HttpImageTagSource,
    ProtocolRegistryReader,
    make_fetch,
)


def running_image(pods: Mapping[str, Any], deployment: str) -> tuple[str, str] | None:
    """The (repository, digest) every ready pod of the deployment runs; None otherwise."""
    owner = re.compile(rf"{re.escape(deployment)}-[a-z0-9]+")
    images: set[str] = set()
    for pod in pods.get("items") or ():
        meta, status = pod.get("metadata", {}), pod.get("status", {})
        if meta.get("deletionTimestamp") or not any(
            owner.fullmatch(ref.get("name", ""))
            for ref in meta.get("ownerReferences") or ()
        ):
            continue
        if not any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in status.get("conditions") or ()
        ):
            continue
        for container in status.get("containerStatuses") or ():
            if container.get("name") == deployment:
                images.add(container.get("imageID", ""))
    if len(images) != 1:
        return None
    name, _, digest = images.pop().rpartition("@")
    repository = name.removeprefix("docker-pullable://").partition("/")[2]
    if not repository or not digest.startswith("sha256:"):
        return None
    return repository, digest


class RunningImageLabels:
    """Reads the running image's labels each time it is called."""

    def __init__(
        self,
        *,
        kubectl: str,
        namespace: str,
        deployment: str,
        registry_url: str,
        timeout_seconds: int,
        registry: ProtocolRegistryReader | None = None,
    ) -> None:
        self._command = [
            *shlex.split(kubectl),
            "get",
            "pods",
            "-n",
            namespace,
            "-o",
            "json",
        ]
        self._namespace = namespace
        self._deployment = deployment
        self._timeout = timeout_seconds
        self._registry = registry
        if registry is None and registry_url:
            self._registry = HttpImageTagSource(
                registry_url, make_fetch(timeout_seconds)
            )

    def __call__(self) -> Mapping[str, str] | None:
        if self._registry is None or not self._namespace:
            return None
        try:
            answer = subprocess.run(
                self._command,
                capture_output=True,
                text=True,
                check=True,
                timeout=self._timeout,
            )
            image = running_image(json.loads(answer.stdout), self._deployment)
            if image is None:
                return None
            return self._registry.image_labels(*image)
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            LookupError,
            AttributeError,
            LabDevBuildError,
        ):
            return None
