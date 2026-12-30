# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What every expected workload of the runtime serves, read from the cluster and the registry (OMN-26906, AC5).

The cluster is read with list calls only: the pods, deployments and replicasets of the one namespace the settings
store names, and its statefulsets and jobs when the record has a row of that kind. A Deployment's serving pods are
reached by id through ReplicaSet and pod, so a pod of an earlier ReplicaSet that still runs is among them; a
StatefulSet's and a Job's pods are reached by their owner's id. Each image is read by the digest the pod reports, through
``ProtocolImageLabels``. The set of generations, pod ids and images is read again after the
labels. A cluster that was not read is ``unread`` on the observation, never an empty set; an unread setting raises
``RunningImageSettingUnreadError``.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Mapping
from typing import Any

from omnibase_core.container import ModelONEXContainer
from omnibase_core.errors.error_service_resolution import ServiceResolutionError

from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.models.image_labels.model_image_labels import (
    ModelImageLabelsReadRequest,
    ModelImageRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_image import (
    read_registry_address,
    read_running_image_settings,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelPodRead,
    ModelRunningBuildObservation,
    ModelRunningBuildReadRequest,
    ModelWorkloadRead,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer_running_image import (
    ModelExpectedWorkload,
    ModelSprintCloserRunningImage,
)
from omnimarket.protocols.protocol_image_labels import ProtocolImageLabels

_LOG = logging.getLogger(__name__)
_KINDS = ("pods", "deployments", "replicasets")
# Listed only when the record has a row of the kind; an unrecorded one is named from its pods' owners.
_RECORDED_KINDS = {"StatefulSet": "statefulsets", "Job": "jobs"}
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
            kind=expected.kind,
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


def _owned_workload(
    expected: ModelExpectedWorkload, listed: Mapping[str, list[dict[str, Any]]]
) -> ModelWorkloadRead:
    """The expected StatefulSet or Job as listed, with every pod it owns that has not ended.

    A Job reports no observed generation and its pod template cannot change, so its pods are all current.
    """
    named = [
        item
        for item in listed[_RECORDED_KINDS[expected.kind]]
        if item["metadata"]["name"] == expected.deployment
        and not item["metadata"].get("deletionTimestamp")
    ]
    if len(named) != 1:
        return ModelWorkloadRead(
            kind=expected.kind,
            deployment=expected.deployment,
            containers=expected.containers,
            found=False,
        )
    meta, spec = named[0]["metadata"], named[0].get("spec") or {}
    status = named[0].get("status") or {}
    job = expected.kind == "Job"
    revision = status.get("updateRevision")
    pods: list[ModelPodRead] = []
    for pod in listed["pods"]:
        held = pod.get("status") or {}
        if not _owned_by(pod, expected.kind, meta["uid"]):
            continue
        if held.get("phase") in _ENDED:
            continue
        labels = pod["metadata"].get("labels") or {}
        images = {
            container["name"]: _image_of(str(container["imageID"]))
            for container in held.get("containerStatuses") or ()
            if container["name"] in expected.containers and container.get("imageID")
        }
        pods.append(
            ModelPodRead(
                pod_id=pod["metadata"]["uid"],
                current=job
                or (
                    bool(revision)
                    and labels.get("controller-revision-hash") == revision
                ),
                images=images,
            )
        )
    generation = _count(meta, "generation")
    return ModelWorkloadRead(
        kind=expected.kind,
        deployment=expected.deployment,
        containers=expected.containers,
        found=True,
        generation_wanted=generation,
        generation_observed=generation if job else _count(status, "observedGeneration"),
        copies_wanted=_count(spec, "parallelism" if job else "replicas"),
        copies_updated=_count(status, "active" if job else "updatedReplicas"),
        copies_ready=_count(status, "ready" if job else "readyReplicas"),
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
    recorded = {row.deployment for row in expected if row.kind == "Deployment"}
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


def _workload_of(
    pod: Mapping[str, Any], listed: Mapping[str, list[dict[str, Any]]]
) -> tuple[str, str] | None:
    """The kind and name of the StatefulSet, Job or Deployment a pod belongs to, or None."""
    for ref in pod["metadata"].get("ownerReferences") or ():
        if ref.get("kind") in _RECORDED_KINDS:
            return ref["kind"], ref["name"]
    for replicaset in listed["replicasets"]:
        if not _owned_by(pod, "ReplicaSet", replicaset["metadata"]["uid"]):
            continue
        for deployment in listed["deployments"]:
            meta = deployment["metadata"]
            if _owned_by(replicaset, "Deployment", meta["uid"]):
                return "Deployment", meta["name"]
    return None


def _unrecorded_serving(
    listed: Mapping[str, list[dict[str, Any]]],
    expected: tuple[ModelExpectedWorkload, ...],
    repositories: set[str],
) -> set[str]:
    """One line per serving container that holds the verdict because the record does not name it.

    A second container of a recorded workload, and any container of a StatefulSet or Job that is not recorded. An
    unrecorded Deployment is named by ``_unrecorded`` only.
    """
    recorded: dict[tuple[str, str], tuple[str, ...]] = {
        (row.kind, row.deployment): row.containers for row in expected
    }
    lines: set[str] = set()
    for pod in listed["pods"]:
        held = pod.get("status") or {}
        workload = _workload_of(pod, listed)
        if held.get("phase") in _ENDED or workload is None:
            continue
        containers = recorded.get(workload)
        if containers is None:
            if workload[0] not in _RECORDED_KINDS:
                continue
            containers = ()
        # An init container that is still running serves beside the others (a sidecar).
        running = [
            status
            for status in held.get("initContainerStatuses") or ()
            if "running" in (status.get("state") or {})
        ]
        for status in (*(held.get("containerStatuses") or ()), *running):
            image = _image_of(str(status.get("imageID", "")))
            if status["name"] in containers or (
                image.rpartition("@")[0] not in repositories
            ):
                continue
            lines.add(
                f"{workload[0].lower()} {workload[1]}: container {status['name']} serves "
                "an image of the runtime's repository and is not in the settings record"
            )
    return lines


def _serving(
    record: ModelSprintCloserRunningImage, timeout: int
) -> tuple[
    tuple[ModelWorkloadRead, ...], tuple[str, ...], dict[str, list[dict[str, Any]]]
]:
    """The expected workloads, the set of their generations, pod ids and images, and the lists read."""
    named = {row.kind for row in record.expected_workloads}
    kinds = (*_KINDS, *(to for kind, to in _RECORDED_KINDS.items() if kind in named))
    listed = {kind: _listed(record, kind, timeout) for kind in kinds}
    workloads = tuple(
        _workload(expected, listed)
        if expected.kind == "Deployment"
        else _owned_workload(expected, listed)
        for expected in record.expected_workloads
    )
    facts = {
        f"generation {row.kind} {row.deployment} {row.generation_wanted}"
        for row in workloads
    } | {
        f"pod {row.kind} {row.deployment} {pod.pod_id} {name} {image}"
        for row in workloads
        for pod in row.pods
        for name, image in (pod.images or {"": ""}).items()
    }
    return workloads, tuple(sorted(facts)), listed


def _read_image(
    labels: ProtocolImageLabels, address: str, image: str
) -> ModelImageRead:
    _, at, digest = image.rpartition("@")
    if not at or not digest.startswith("sha256:"):
        return ModelImageRead(image=image, reason="the pod names no image digest")
    read = labels.handle(
        ModelImageLabelsReadRequest(registry_address=address, image=image)
    )
    if read.image != image:
        return ModelImageRead(
            image=image, reason=f"the labels answer names another image: {read.image}"
        )
    return read


class HandlerRunningBuildRead:
    """Reads the settings, then the expected workloads and the labels of their images, each time it is called.

    The labels are read by the ``ProtocolImageLabels`` its container holds. With no container, or none registered,
    the reading is ``unread``.
    """

    def __init__(self, container: ModelONEXContainer | None) -> None:
        self._container = container

    def _labels(self) -> ProtocolImageLabels | None:
        if self._container is None:
            return None
        key: Any = ProtocolImageLabels
        try:
            found: ProtocolImageLabels = self._container.get_service(key)
        except ServiceResolutionError:
            return None
        return found

    def handle(
        self, request: ModelRunningBuildReadRequest
    ) -> ModelRunningBuildObservation:
        record = read_running_image_settings()
        address = read_registry_address(
            request.registry_setting_name, request.registry_setting_folder
        )
        timeout = request.timeout_seconds
        labels = self._labels()
        if labels is None:
            return ModelRunningBuildObservation(
                unread="the image labels were not read: no container gave a ProtocolImageLabels"
            )
        try:
            workloads, first, listed = _serving(record, timeout)
            run = dict.fromkeys(
                image
                for row in workloads
                for pod in row.pods
                for image in pod.images.values()
            )
            images = tuple(_read_image(labels, address, image) for image in run)
            _, second, listed_again = _serving(record, timeout)
            repositories = {image.rpartition("@")[0] for image in run if "@" in image}
            unrecorded = _unrecorded(listed, record.expected_workloads, repositories)
            # Both readings, so that a pod that appears between them is named.
            unrecorded_serving = tuple(
                sorted(
                    _unrecorded_serving(listed, record.expected_workloads, repositories)
                    | _unrecorded_serving(
                        listed_again, record.expected_workloads, repositories
                    )
                )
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
            unrecorded_serving=unrecorded_serving,
            workloads=workloads,
            images=images,
            first_read=first,
            second_read=second,
            labels=next((read.labels[0] for read in images if read.labels), None),
        )


__all__ = ["HandlerRunningBuildRead"]
