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
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.lab_rollout_decision import parse_build_tag
from omnimarket.models.model_runtime_host_reads import ModelRuntimeRepoRef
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
) -> tuple[datetime, str, dict[str, Any]]:
    """The start time, name and document of the newest pod the runtime deployment owns."""
    document = json.loads(_kubectl(kube, run, "get", "pods", "-o", "json"))
    pods: list[tuple[datetime, str, dict[str, Any]]] = []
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
    return max(pods, key=lambda found: (found[0], found[1]))


def newest_pod(kube: ModelMcrKubernetesRead, run: Runner) -> tuple[str, datetime]:
    """The name and start time of the newest pod the runtime deployment owns."""
    started_at, name, _ = _newest(kube, run)
    return name, started_at


def pod_image_provenance(
    kube: ModelMcrKubernetesRead,
    repo_refs: Sequence[ModelRuntimeRepoRef],
    home: Path,
    git_timeout_seconds: int,
    run: Runner,
) -> dict[str, Any]:
    """The running build's provenance document, from the newest runtime pod's image tag (OMN-25484).

    The reading account holds no exec right, so the file inside the image cannot be read. The tag is
    ``<UTC stamp>-<8 hex>`` and the hex names one commit of the repository that triggered the build: the one
    recorded repository whose clone holds it gets that commit at its ``ref_path``. Every other recorded repository
    has no ref in the document, so the provenance reader names it unread and never "not in the build". A tag that
    does not parse, or a commit no clone or more than one clone holds, raises ``ValueError``.
    """
    pod = _newest(kube, run)[2]
    containers = (pod.get("spec") or {}).get("containers") or []
    image = str(containers[0].get("image", "")) if containers else ""
    parsed = parse_build_tag(image.rsplit(":", 1)[-1])
    if parsed is None:
        raise ValueError("the runtime pod's image tag does not name a build")
    built_at, short = parsed
    holders: list[tuple[ModelRuntimeRepoRef, str]] = []
    for entry in repo_refs:
        argv = ["git", "-C", str(home / entry.clone_relpath), "rev-parse"]
        argv += ["--verify", "--quiet", f"{short}^{{commit}}"]
        done = run(argv, None, git_timeout_seconds)
        if done.returncode == 0:
            holders.append((entry, done.stdout.decode().strip()))
    if len(holders) != 1:
        raise ValueError(
            f"the image tag's commit {short} is in {len(holders)} recorded clones, not one"
        )
    entry, sha = holders[0]
    document: dict[str, Any] = {"build_time": built_at.isoformat()}
    node = document
    for key in entry.ref_path[:-1]:
        node = node.setdefault(key, {})
    node[entry.ref_path[-1]] = sha
    return document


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
