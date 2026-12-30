# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The labels behind one image digest, read from the registry over HTTP (OMN-26906, AC5).

Every manifest and config is checked against its own digest, an index is read for every platform and the attestation
entry is left out. An answer that is cut, refused or not what the digest names leaves the image unread, with the reason.
How long one answer is waited for is the node's stored record; unread, no call is made and the reason names the key.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_process_overlay_store,
)
from omnimarket.models.image_labels.model_image_labels import (
    ModelImageLabelsReadRequest,
    ModelImageLabelsReadSettings,
    ModelImageRead,
)

NODE_NAME = "node_image_labels_read_effect"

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
    request: ModelImageLabelsReadRequest,
    timeout: int,
    repository: str,
    kind: str,
    digest: object,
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
            timeout=timeout,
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
    request: ModelImageLabelsReadRequest, timeout: int, repository: str, digest: str
) -> tuple[dict[str, str], ...]:
    """The labels of each runnable manifest: the image itself, or every platform of an index."""
    top = _pinned(request, timeout, repository, "manifests", digest)
    images = [top]
    children = top.get("manifests")
    if isinstance(children, list):
        images = [
            _pinned(request, timeout, repository, "manifests", child["digest"])
            for child in children
            if (child.get("annotations") or {}).get("vnd.docker.reference.type")
            != "attestation-manifest"
        ]
    if not images:
        raise LabDevBuildError("no runnable manifest")
    found: list[dict[str, str]] = []
    for image in images:
        config: Any = image["config"]
        blob: Any = _pinned(request, timeout, repository, "blobs", config["digest"])
        labels = blob["config"].get("Labels") or {}
        found.append({str(key): str(value) for key, value in labels.items()})
    return tuple(found)


def _stored_timeout() -> int:
    """The stored time one registry answer is waited for; raises LabDevBuildError that names the key.

    Read now, from the store ``read_running_image_settings`` reads: the declared one, else the lane's settings topic
    through a reader of its own (OMN-28663).
    """
    try:
        store, _inputs = resolve_process_overlay_store(own_reader=True)
        if store is None:
            raise LookupError("no settings store is declared")
        settings = load_store_setting(
            NODE_NAME,
            ModelImageLabelsReadSettings,
            store=store,
            missing_message="the settings store holds no record",
        )
    except Exception as error:  # every failure is one answer: not read
        raise LabDevBuildError(
            f"registry_call_timeout_seconds not read: {error}"
        ) from error
    return settings.registry_call_timeout_seconds


class HandlerImageLabelsRead:
    """Reads the labels of the ``repository@digest`` it is asked for."""

    def handle(self, request: ModelImageLabelsReadRequest) -> ModelImageRead:
        repository, _, digest = request.image.rpartition("@")
        try:
            return ModelImageRead(
                image=request.image,
                labels=_labels_behind(request, _stored_timeout(), repository, digest),
            )
        except _UNREADABLE as exc:
            return ModelImageRead(image=request.image, reason=str(exc)[:200])


__all__ = ["HandlerImageLabelsRead"]
