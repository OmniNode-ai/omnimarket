# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the cluster says about a copy: what would be switched off, its use and its volume pin."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_lab_copy_lease_effect.handlers.kube_api import (
    ProtocolLabCopyKube,
)
from omnimarket.nodes.node_lab_copy_lease_effect.handlers.ledger_reading import (
    parse_stamp,
)
from omnimarket.nodes.node_lab_copy_lease_effect.models import (
    ModelLabCopyLeaseSettings,
)

WORKLOAD_PLURALS = ("deployments", "statefulsets")
_REQUEST_RE = re.compile(r'"(?:GET|HEAD|POST|PUT|PATCH|DELETE) (\S+) HTTP/')


def _name(item: dict[str, Any]) -> str:
    return str(item["metadata"]["name"])


def _keeps_data(workload: dict[str, Any], data_volume_names: tuple[str, ...]) -> bool:
    volumes = workload["spec"]["template"]["spec"].get("volumes") or []
    return any("emptyDir" in v and v["name"] in data_volume_names for v in volumes)


def running_workloads(
    kube: ProtocolLabCopyKube, namespace: str, settings: ModelLabCopyLeaseSettings
) -> dict[str, dict[str, Any]]:
    """``plural/name`` of every workload that has replicas and keeps no data in the pod."""
    return {
        f"{plural}/{_name(item)}": item
        for plural in WORKLOAD_PLURALS
        for item in kube.items(namespace, plural)
        if int(item["spec"].get("replicas", 1)) > 0
        and not _keeps_data(item, settings.data_volume_names)
    }


def active_cronjobs(kube: ProtocolLabCopyKube, namespace: str) -> list[str]:
    return [
        _name(item)
        for item in kube.items(namespace, "cronjobs")
        if not item["spec"].get("suspend")
    ]


def _created_since(item: dict[str, Any], since: datetime) -> bool:
    created = parse_stamp(item["metadata"].get("creationTimestamp"))
    return created is None or created >= since


def cluster_use(
    kube: ProtocolLabCopyKube,
    namespace: str,
    workloads: dict[str, dict[str, Any]],
    since: datetime,
    settings: ModelLabCopyLeaseSettings,
) -> str | None:
    """Why the copy counts as used since ``since``, or None.

    A request that is not a probe, a Job no CronJob owns, or a new ReplicaSet (an apply or a
    rollout). A connection that sends no such request is not seen here.
    """
    for deployment in settings.request_log_deployments:
        if f"deployments/{deployment}" not in workloads:
            continue
        log = kube.deployment_log(namespace, deployment, settings.idle_window_seconds)
        for path in _REQUEST_RE.findall(log):
            if path.split("?", 1)[0] not in settings.ignored_request_paths:
                return f"request to {deployment}"
    for job in kube.items(namespace, "jobs"):
        if not job["metadata"].get("ownerReferences") and _created_since(job, since):
            return f"job {_name(job)}"
    for replicaset in kube.items(namespace, "replicasets"):
        if _created_since(replicaset, since):
            return f"rollout {_name(replicaset)}"
    return None


def unpinned_volume(
    kube: ProtocolLabCopyKube,
    namespace: str,
    workloads: dict[str, dict[str, Any]],
) -> str | None:
    """A claim kept in a host folder that neither the volume nor its workload pins to a node.

    Scaling such a workload back can start it on another node, on an empty folder.
    """
    claims = {
        _name(c): c["spec"].get("volumeName")
        for c in kube.items(namespace, "persistentvolumeclaims")
    }
    for workload in workloads.values():
        pod = workload["spec"]["template"]["spec"]
        if pod.get("nodeSelector") or (pod.get("affinity") or {}).get("nodeAffinity"):
            continue
        for volume in pod.get("volumes") or []:
            claim = (volume.get("persistentVolumeClaim") or {}).get("claimName")
            if not claim or not claims.get(claim):
                continue
            spec = kube.persistent_volume(str(claims[claim]))["spec"]
            if ("hostPath" in spec or "local" in spec) and not spec.get("nodeAffinity"):
                return str(claim)
    return None
