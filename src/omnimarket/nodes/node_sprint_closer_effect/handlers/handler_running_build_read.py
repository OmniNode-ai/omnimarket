# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What every expected workload of the runtime serves, read from the cluster and the registry (OMN-26906, AC5).

The cluster is read with list calls only: the pods, deployments and replicasets of the one namespace the settings
store names. A workload's serving pods are reached by id through Deployment, ReplicaSet and pod, so a pod of an
earlier ReplicaSet that still runs is among them. Each image is read by the digest the pod reports, and every manifest
and config is checked against its own digest. The set of generations, pod ids and images is read again after the
labels. A cluster that was not read is ``unread`` on the observation, never an empty set; an unread setting raises
``RunningImageSettingUnreadError``.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Mapping
from typing import Any

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.handlers.lab_dev_build_reads import HttpImageTagSource, make_fetch
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_image import (
    read_registry_address,
    read_running_image_settings,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelImageRead,
    ModelPodRead,
    ModelRunningBuildObservation,
    ModelRunningBuildReadRequest,
    ModelWorkloadRead,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer_running_image import (
    ModelExpectedWorkload,
    ModelSprintCloserRunningImage,
)

_LOG = logging.getLogger(__name__)
_KINDS = ("pods", "deployments", "replicasets")
_REVISION = "deployment.kubernetes.io/revision"
_ENDED = ("Succeeded", "Failed")
_UNREADABLE = (
    OSError,
    subprocess.SubprocessError,
    ValueError,
    LookupError,
    AttributeError,
    TypeError,
    LabDevBuildError,
)


class _ImageByDigest(HttpImageTagSource):
    """The labels behind one digest; the digest of every manifest and config is the one of its bytes."""

    def labels_behind(self, repository: str, digest: str) -> tuple[dict[str, str], ...]:
        """The labels of each runnable manifest: the image itself, or every platform of an index."""
        top = self._pinned_document(repository, "manifests", digest)
        images = [top]
        children = top.get("manifests")
        if isinstance(children, list):
            images = [
                self._pinned_document(repository, "manifests", child["digest"])
                for child in children
                if (child.get("annotations") or {}).get("vnd.docker.reference.type")
                != "attestation-manifest"
            ]
        if not images:
            raise LabDevBuildError("no runnable manifest")
        found: list[dict[str, str]] = []
        for image in images:
            config: Any = image["config"]
            blob: Any = self._pinned_document(repository, "blobs", config["digest"])
            labels = blob["config"].get("Labels") or {}
            found.append({str(key): str(value) for key, value in labels.items()})
        return tuple(found)


def _listed(
    record: ModelSprintCloserRunningImage, kind: str, timeout: int
) -> list[dict[str, Any]]:
    """One list call. A reply with no item list, or one that says it was cut, was not read."""
    answer = subprocess.run(
        [record.cluster_command, "get", kind, "-n", record.namespace, "-o", "json"],
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    )
    document = json.loads(answer.stdout)
    items = document["items"]
    meta = document.get("metadata") or {}
    if (
        not isinstance(items, list)
        or meta.get("continue")
        or meta.get("remainingItemCount")
    ):
        raise LabDevBuildError(f"the list of {kind} is cut or malformed")
    return items


def _owned_by(item: Mapping[str, Any], kind: str, uid: str) -> bool:
    return any(
        ref.get("kind") == kind and ref.get("uid") == uid
        for ref in item["metadata"].get("ownerReferences") or ()
    )


def _image_of(image_id: str) -> str:
    """``repository@digest`` from a container status; an id that names no digest is kept as it is."""
    name, at, digest = image_id.rpartition("@")
    repository = name.removeprefix("docker-pullable://").partition("/")[2]
    if not at or not repository or not digest.startswith("sha256:"):
        return image_id
    return f"{repository}@{digest}"


def _count(document: Mapping[str, Any], key: str) -> int | None:
    value = document.get(key)
    return value if isinstance(value, int) else None


def _workload(
    expected: ModelExpectedWorkload, listed: Mapping[str, list[dict[str, Any]]]
) -> ModelWorkloadRead:
    """The expected deployment as listed, with every pod of its replicasets that has not ended.

    A deployment marked for deletion is not there, whatever its status still says.
    """
    named = [
        item
        for item in listed["deployments"]
        if item["metadata"]["name"] == expected.deployment
        and not item["metadata"].get("deletionTimestamp")
    ]
    if len(named) != 1:
        return ModelWorkloadRead(
            deployment=expected.deployment,
            containers=expected.containers,
            found=False,
        )
    meta, spec = named[0]["metadata"], named[0].get("spec") or {}
    status = named[0].get("status") or {}
    owned = [
        item
        for item in listed["replicasets"]
        if _owned_by(item, "Deployment", meta["uid"])
    ]
    revision = (meta.get("annotations") or {}).get(_REVISION)
    newest = [
        item["metadata"]["uid"]
        for item in owned
        if revision
        and (item["metadata"].get("annotations") or {}).get(_REVISION) == revision
    ]
    current = newest[0] if len(newest) == 1 else None
    pods: list[ModelPodRead] = []
    for replicaset in owned:
        uid = replicaset["metadata"]["uid"]
        for pod in listed["pods"]:
            held = pod.get("status") or {}
            if not _owned_by(pod, "ReplicaSet", uid) or held.get("phase") in _ENDED:
                continue
            images = {
                container["name"]: _image_of(str(container["imageID"]))
                for container in held.get("containerStatuses") or ()
                if container["name"] in expected.containers and container.get("imageID")
            }
            pods.append(
                ModelPodRead(
                    pod_id=pod["metadata"]["uid"],
                    current=uid == current,
                    images=images,
                )
            )
    return ModelWorkloadRead(
        deployment=expected.deployment,
        containers=expected.containers,
        found=True,
        generation_wanted=_count(meta, "generation"),
        generation_observed=_count(status, "observedGeneration"),
        copies_wanted=_count(spec, "replicas"),
        copies_updated=_count(status, "updatedReplicas"),
        copies_ready=_count(status, "readyReplicas"),
        pods=tuple(pods),
    )


def _serves(pod: Mapping[str, Any], repositories: set[str]) -> bool:
    """Whether a pod that has not ended runs an image of one of the repositories."""
    held = pod.get("status") or {}
    return held.get("phase") not in _ENDED and any(
        _image_of(str(container.get("imageID", ""))).rpartition("@")[0] in repositories
        for container in held.get("containerStatuses") or ()
    )


def _unrecorded(
    listed: Mapping[str, list[dict[str, Any]]],
    expected: tuple[ModelExpectedWorkload, ...],
    repositories: set[str],
) -> tuple[str, ...]:
    """Deployments and pods without an owner that serve one of the repositories and are not in the record."""
    recorded = {row.deployment for row in expected}
    serving = [pod for pod in listed["pods"] if _serves(pod, repositories)]
    found: list[str] = []
    for deployment in listed["deployments"]:
        meta = deployment["metadata"]
        if meta["name"] in recorded:
            continue
        sets = [
            item["metadata"]["uid"]
            for item in listed["replicasets"]
            if _owned_by(item, "Deployment", meta["uid"])
        ]
        if any(_owned_by(pod, "ReplicaSet", uid) for uid in sets for pod in serving):
            found.append(f"deployment {meta['name']}")
    found.extend(
        f"pod {pod['metadata'].get('name', pod['metadata']['uid'])}"
        for pod in serving
        if not pod["metadata"].get("ownerReferences")
    )
    return tuple(sorted(found))


def _serving(
    record: ModelSprintCloserRunningImage, timeout: int
) -> tuple[
    tuple[ModelWorkloadRead, ...], tuple[str, ...], dict[str, list[dict[str, Any]]]
]:
    """The expected workloads, the set of their generations, pod ids and images, and the three lists."""
    listed = {kind: _listed(record, kind, timeout) for kind in _KINDS}
    workloads = tuple(
        _workload(expected, listed) for expected in record.expected_workloads
    )
    facts = {
        f"generation {row.deployment} {row.generation_wanted}" for row in workloads
    } | {
        f"pod {row.deployment} {pod.pod_id} {name} {image}"
        for row in workloads
        for pod in row.pods
        for name, image in (pod.images or {"": ""}).items()
    }
    return workloads, tuple(sorted(facts)), listed


def _read_image(registry: _ImageByDigest, image: str) -> ModelImageRead:
    repository, at, digest = image.rpartition("@")
    if not at or not digest.startswith("sha256:"):
        return ModelImageRead(image=image, reason="the pod names no image digest")
    try:
        return ModelImageRead(
            image=image, labels=registry.labels_behind(repository, digest)
        )
    except _UNREADABLE as exc:
        return ModelImageRead(image=image, reason=str(exc)[:200])


class HandlerRunningBuildRead:
    """Reads the settings, then the expected workloads and the labels of their images, each time it is called."""

    def handle(
        self, request: ModelRunningBuildReadRequest
    ) -> ModelRunningBuildObservation:
        record = read_running_image_settings()
        address = read_registry_address(
            request.registry_setting_name, request.registry_setting_folder
        )
        timeout = request.timeout_seconds
        registry = _ImageByDigest(address, make_fetch(timeout))
        try:
            workloads, first, listed = _serving(record, timeout)
            run = dict.fromkeys(
                image
                for row in workloads
                for pod in row.pods
                for image in pod.images.values()
            )
            images = tuple(_read_image(registry, image) for image in run)
            _, second, _ = _serving(record, timeout)
            unrecorded = _unrecorded(
                listed,
                record.expected_workloads,
                {image.rpartition("@")[0] for image in run if "@" in image},
            )
        except _UNREADABLE as exc:
            return ModelRunningBuildObservation(
                unread=f"the cluster was not read: {type(exc).__name__}: {exc}"[:300]
            )
        for name in unrecorded:
            _LOG.warning(
                "%s serves an image of the runtime's repository and is not in the settings record",
                name,
            )
        return ModelRunningBuildObservation(
            unrecorded=unrecorded,
            workloads=workloads,
            images=images,
            first_read=first,
            second_read=second,
            labels=next((read.labels[0] for read in images if read.labels), None),
        )


__all__ = ["HandlerRunningBuildRead"]
