# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The labels behind one image digest, read from the registry over HTTP (OMN-26906, AC5).

Every manifest and config is checked against its own digest, an index is read for every platform and the attestation
entry is left out. An answer that is cut, refused or not what the digest names leaves the image unread, with the reason.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelImageLabelsReadRequest,
    ModelImageRead,
)

_MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
    )
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_UNREADABLE = (
    httpx.HTTPError,
    httpx.InvalidURL,
    OSError,
    ValueError,
    LookupError,
    AttributeError,
    TypeError,
    LabDevBuildError,
)


def _pinned(
    request: ModelImageLabelsReadRequest, repository: str, kind: str, digest: object
) -> dict[str, Any]:
    """One manifest or blob, accepted only when its bytes hash to the digest it was asked by."""
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise LabDevBuildError("missing descriptor digest")
    url = f"{request.registry_address.rstrip('/')}/v2/{repository}/{kind}/{digest}"
    accept = _MANIFEST_ACCEPT if kind == "manifests" else "application/octet-stream"
    try:
        answer = httpx.get(
            url,
            headers={"Accept": accept, "Accept-Encoding": "identity"},
            timeout=request.timeout_seconds,
            follow_redirects=True,
        )
        answer.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise LabDevBuildError(f"cannot read {url}: {error}") from error
    if "sha256:" + hashlib.sha256(answer.content).hexdigest() != digest:
        raise LabDevBuildError("registry descriptor mismatch")
    parsed = json.loads(answer.content)
    if not isinstance(parsed, dict):
        raise LabDevBuildError("image descriptor is not an object")
    return parsed


def _labels_behind(
    request: ModelImageLabelsReadRequest, repository: str, digest: str
) -> tuple[dict[str, str], ...]:
    """The labels of each runnable manifest: the image itself, or every platform of an index."""
    top = _pinned(request, repository, "manifests", digest)
    images = [top]
    children = top.get("manifests")
    if isinstance(children, list):
        images = [
            _pinned(request, repository, "manifests", child["digest"])
            for child in children
            if (child.get("annotations") or {}).get("vnd.docker.reference.type")
            != "attestation-manifest"
        ]
    if not images:
        raise LabDevBuildError("no runnable manifest")
    found: list[dict[str, str]] = []
    for image in images:
        config: Any = image["config"]
        blob: Any = _pinned(request, repository, "blobs", config["digest"])
        labels = blob["config"].get("Labels") or {}
        found.append({str(key): str(value) for key, value in labels.items()})
    return tuple(found)


class HandlerImageLabelsRead:
    """Reads the labels of the ``repository@digest`` it is asked for."""

    def handle(self, request: ModelImageLabelsReadRequest) -> ModelImageRead:
        repository, _, digest = request.image.rpartition("@")
        try:
            return ModelImageRead(
                image=request.image,
                labels=_labels_behind(request, repository, digest),
            )
        except _UNREADABLE as exc:
            return ModelImageRead(image=request.image, reason=str(exc)[:200])


__all__ = ["HandlerImageLabelsRead"]
