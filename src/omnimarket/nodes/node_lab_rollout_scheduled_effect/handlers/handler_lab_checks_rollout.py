# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Apply the tracked lab-checks manifests with the lab-checks deploy login (OMN-28166).

The overlay's apply script moves only the images of CronJobs the cluster already has, so a new check job stayed missing
until somebody applied it by hand. This applies every tracked CronJob and volume claim, one at a time: a CronJob the
cluster has keeps its images, broker aliases and suspend value; a new one takes the images and aliases its siblings run.
An object that cannot be applied is named and does not stop the others. The namespace and volumes are a lab admin's.

The host unit calls it through ``runtime_lab_checks_rollout``.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from subprocess import TimeoutExpired
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_checks_rollout import (
    ModelLabChecksNotApplied,
    ModelLabChecksRolloutReceipt,
    ModelLabChecksRolloutRequest,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

#: The kinds applied, in this order: a new job's claim exists before the job does.
APPLIED_KINDS = ("PersistentVolumeClaim", "CronJob")


def _pod(job: Mapping[str, Any]) -> dict[str, Any]:
    pod: dict[str, Any] = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return pod


def _containers(pod: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [*pod.get("initContainers", []), *pod.get("containers", [])]


def _running(
    docs: list[dict[str, Any]], live: Mapping[str, dict[str, Any]]
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The image most installed jobs run for each manifest image name, and the broker aliases one of them carries."""
    seen: dict[str, Counter[str]] = {}
    aliases: list[dict[str, str]] = []
    for doc in docs:
        installed = live.get(doc["metadata"]["name"])
        if doc["kind"] != "CronJob" or installed is None:
            continue
        aliases = aliases or _pod(installed).get("hostAliases", [])
        images = {c["name"]: c["image"] for c in _containers(_pod(installed))}
        for container in _containers(_pod(doc)):
            if container["name"] in images:
                seen.setdefault(container["image"], Counter())[
                    images[container["name"]]
                ] += 1
    # Most jobs first; between equals the greatest reference, the newer timestamped tag.
    return {
        name: max(counts.items(), key=lambda item: (item[1], item[0]))[0]
        for name, counts in seen.items()
    }, aliases


def _on_running_images(
    doc: dict[str, Any],
    installed: Mapping[str, Any] | None,
    running: Mapping[str, str],
    aliases: list[dict[str, str]],
) -> str:
    """Put the running images, aliases and suspend value on ``doc``; return why it cannot be applied, or ''."""
    pod = _pod(doc)
    kept = _pod(installed) if installed else {}
    own = {c["name"]: c["image"] for c in _containers(kept)}
    for container in _containers(pod):
        image = own.get(container["name"]) or running.get(container["image"])
        if image is None:
            return f"no installed CronJob runs an image for {container['image']}"
        container["image"] = image
    if not pod.get("hostAliases"):
        found = kept.get("hostAliases") or aliases
        if found:
            pod["hostAliases"] = found
    if installed and "suspend" in installed["spec"]:
        doc["spec"]["suspend"] = installed["spec"]["suspend"]
    return ""


class HandlerLabChecksRollout:
    """Render the tracked directory at the ref, then apply each object with the deploy login."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._ctx = container.get_service(LabRolloutContext)

    def handle(
        self, request: ModelLabChecksRolloutRequest
    ) -> ModelLabChecksRolloutReceipt:
        docs = self._render(request)
        listed = json.loads(
            self._kubectl(
                ("kubectl", "get", "cronjobs", "-n", request.namespace, "-o", "json")
            )
        )
        live = {item["metadata"]["name"]: item for item in listed["items"]}
        running, aliases = _running(docs, live)
        applied: list[str] = []
        failed: list[ModelLabChecksNotApplied] = []
        for kind in APPLIED_KINDS:
            for doc in (d for d in docs if d["kind"] == kind):
                name = doc["metadata"]["name"]
                reason = ""
                if kind == "CronJob":
                    reason = _on_running_images(doc, live.get(name), running, aliases)
                if not reason:
                    try:
                        self._kubectl(
                            ("kubectl", "apply", "-n", request.namespace, "-f", "-"),
                            stdin=yaml.safe_dump(doc, sort_keys=False),
                        )
                    except (LabRolloutCommandError, TimeoutExpired) as exc:
                        reason = str(exc)
                if reason:
                    failed.append(
                        ModelLabChecksNotApplied(name=f"{kind}/{name}", reason=reason)
                    )
                else:
                    applied.append(f"{kind}/{name}")
        return ModelLabChecksRolloutReceipt(
            applied=tuple(applied), not_applied=tuple(failed)
        )

    def _kubectl(self, argv: tuple[str, ...], *, stdin: str | None = None) -> str:
        return self._ctx.run_with_kubeconfig("deploy_kubeconfig", argv, stdin=stdin)

    def _render(self, request: ModelLabChecksRolloutRequest) -> list[dict[str, Any]]:
        """The manifests at the ref, rendered from an archive so the clone's working tree is never read."""
        with tempfile.TemporaryDirectory(prefix="lab-checks-rollout-") as root:
            tarball = str(Path(root) / "overlay.tar")
            self._ctx.run(
                (
                    "git",
                    "-C",
                    str(request.overlay_clone),
                    "archive",
                    "--format=tar",
                    f"--output={tarball}",
                    request.ref,
                )
            )
            self._ctx.run(("tar", "-x", "-f", tarball, "-C", root))
            rendered = self._ctx.run(
                ("kubectl", "kustomize", str(Path(root) / request.directory))
            )
        docs = [doc for doc in yaml.safe_load_all(rendered) if doc]
        if not any(doc["kind"] == "CronJob" for doc in docs):
            raise LabRolloutCommandError(f"{request.directory} renders no CronJob")
        return docs
