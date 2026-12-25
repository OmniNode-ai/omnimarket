# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev runtime's log and start time, read from the dev Kubernetes deployment.

Two read-only kubectl calls, verbs ``get`` and ``logs`` only: ``get pods -o json`` names the newest pod the runtime
deployment owns (its ``status.startTime`` is the build start) and ``logs <pod>`` is the log the run lines come from. The
pod log is kept by size, so a read also records the first and last timestamp it held. A call that fails, a deployment
with no pod or a log with no timestamp raises ``ValueError`` naming the cause; the caller reads that as unread.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_merged_change_reading_effect.models.model_merged_change_reading_run import (
    ModelMcrKubernetesRead,
    ModelMcrLogLabels,
)

Runner = Callable[
    [Sequence[str], bytes | None, int], "subprocess.CompletedProcess[bytes]"
]

_ALLOWED_VERBS = ("get", "logs")


class ModelKubernetesLogRead(BaseModel):
    """What one read of the deployment gave: the log text, the newest pod's start and the log's window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    started_at: datetime
    first_at: datetime
    last_at: datetime


def _kubectl(kube: ModelMcrKubernetesRead, run: Runner, verb: str, *args: str) -> bytes:
    if verb not in _ALLOWED_VERBS:
        raise ValueError(f"kubectl {verb} is not a read verb of this source")
    argv = [*kube.kubectl_command, "-n", kube.namespace, verb, *args]
    try:
        done = run(argv, None, kube.timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"kubectl {verb} timed out after {exc.timeout} s") from exc
    except OSError as exc:
        raise ValueError(f"kubectl {verb} could not run: {exc}") from exc
    if done.returncode:
        reason = done.stderr.decode(errors="replace").strip()[:200]
        raise ValueError(f"kubectl {verb} exited {done.returncode}: {reason}")
    return done.stdout


def _owned_by(pod: dict[str, object], deployment: str) -> bool:
    """A pod of the deployment: its ReplicaSet owner is ``<deployment>-<hash>`` (no dash in the hash)."""
    pattern = re.compile(rf"^{re.escape(deployment)}-[a-z0-9]+$")
    metadata = pod.get("metadata")
    owners = metadata.get("ownerReferences") if isinstance(metadata, dict) else None
    return any(
        isinstance(owner, dict) and pattern.match(str(owner.get("name", "")))
        for owner in owners or []
    )


def _newest(
    kube: ModelMcrKubernetesRead, run: Runner
) -> tuple[datetime, str, dict[str, object]]:
    """The start time, name and document of the newest pod the runtime deployment owns."""
    document = json.loads(_kubectl(kube, run, "get", "pods", "-o", "json"))
    pods: list[tuple[datetime, str, dict[str, object]]] = []
    for pod in document.get("items", []):
        started = (pod.get("status") or {}).get("startTime")
        if _owned_by(pod, kube.deployment) and started:
            pods.append(
                (
                    datetime.fromisoformat(started).astimezone(UTC),
                    pod["metadata"]["name"],
                    pod,
                )
            )
    if not pods:
        raise ValueError(f"the {kube.deployment} deployment has no pod")
    return max(pods, key=lambda found: found[:2])


def newest_pod(kube: ModelMcrKubernetesRead, run: Runner) -> tuple[str, datetime]:
    """The name and start time of the newest pod the runtime deployment owns."""
    started_at, name, _ = _newest(kube, run)
    return name, started_at


def newest_pod_image(kube: ModelMcrKubernetesRead, run: Runner) -> str:
    """The first container image of the newest pod the runtime deployment owns."""
    spec = _newest(kube, run)[2]["spec"]
    containers = spec["containers"] if isinstance(spec, dict) else []
    return str(containers[0]["image"])


def log_window(text: str, labels: ModelMcrLogLabels) -> tuple[datetime, datetime]:
    """The first and last timestamp (the runtime log's own format, UTC) of a log text."""
    width = len(datetime(2000, 1, 1).strftime(labels.time_format))
    stamps: list[datetime] = []
    for line in text.splitlines():
        try:
            stamps.append(
                datetime.strptime(line[:width], labels.time_format).replace(tzinfo=UTC)
            )
        except ValueError:
            continue
    if not stamps:
        raise ValueError("the log holds no timestamped line")
    return min(stamps), max(stamps)


def read_kubernetes_log(
    kube: ModelMcrKubernetesRead, labels: ModelMcrLogLabels, run: Runner
) -> ModelKubernetesLogRead:
    """Read the newest runtime pod and its log; the log text is the whole log, filtered by the caller's patterns."""
    name, started_at = newest_pod(kube, run)
    text = _kubectl(kube, run, "logs", name).decode(errors="replace")
    first_at, last_at = log_window(text, labels)
    return ModelKubernetesLogRead(
        text=text, started_at=started_at, first_at=first_at, last_at=last_at
    )
