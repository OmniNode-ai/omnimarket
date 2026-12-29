# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Moves the work record writer to the roll's build, alone, and puts it back if it does not come up (OMN-27589).

The scheduled roll calls it after its check passed. The writer is one Deployment whose one container keeps its own
image repository and takes the roll's tag; a held, absent or stopped writer is left as it is.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ImageTagReader,
    LabRolloutBundleMissingError,
    LabRolloutCommandError,
    LabRolloutContext,
    repository_of,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRecordWriterMoveRequest,
    ModelRecordWriterMoveResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    ProtocolMemberHolds,
)


class HandlerRecordWriterMove:
    """Move the record writer's container to the requested tag and wait for it."""

    def __init__(
        self,
        *,
        ctx: LabRolloutContext,
        tags: ImageTagReader,
        declared: Mapping[str, object],
        holds: ProtocolMemberHolds,
    ) -> None:
        self._ctx = ctx
        self._tags = tags
        self._declared = declared
        self._holds = holds

    @property
    def name(self) -> str:
        """The writer's Deployment."""
        return str(self._declared["record_writer_deployment"])

    @property
    def _container(self) -> str:
        return str(self._declared["record_writer_container"])

    def _set(self, namespace: str, image: str) -> None:
        base = ("kubectl", "--namespace", namespace)
        target = f"deployment/{self.name}"
        self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig",
            (*base, "set", "image", target, f"{self._container}={image}"),
        )
        self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig", (*base, "rollout", "status", target)
        )

    def _running(self, namespace: str) -> str:
        """The writer's image now; empty when the namespace runs no writer."""
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "deployment",
                self.name,
                "--ignore-not-found",
                "-o",
                "json",
            ),
        )
        spec = json.loads(out).get("spec", {}) if out.strip() else {}
        if not spec or spec.get("replicas", 1) == 0:
            return ""
        for found in spec["template"]["spec"]["containers"]:
            if found.get("name") == self._container and ":" in str(found.get("image")):
                return str(found["image"])
        raise LabRolloutCommandError(
            f"the record writer {self.name} has no tagged container {self._container}"
        )

    def handle(
        self, request: ModelRecordWriterMoveRequest
    ) -> ModelRecordWriterMoveResult:
        """Move the writer; raise when it did not come up, after putting it back on the image it ran."""
        if self.name in self._holds.names:
            return ModelRecordWriterMoveResult(
                note=f"the record writer {self.name} is held and stays"
            )
        running = self._running(request.namespace)
        image, _, before = running.rpartition(":")
        if not running or before == request.tag:
            return ModelRecordWriterMoveResult()
        repository = repository_of(image)
        if request.tag not in self._tags.read_repository_tags(repository):
            raise LabRolloutBundleMissingError(repository, request.tag)
        try:
            self._set(request.namespace, f"{image}:{request.tag}")
        except Exception as exc:
            self._set(request.namespace, running)
            raise LabRolloutCommandError(
                f"the record writer {self.name} did not come up and is back on {before}: {exc}"
            ) from exc
        return ModelRecordWriterMoveResult(
            note=f"then the record writer {self.name} moved alone"
        )


__all__: list[str] = ["HandlerRecordWriterMove"]
