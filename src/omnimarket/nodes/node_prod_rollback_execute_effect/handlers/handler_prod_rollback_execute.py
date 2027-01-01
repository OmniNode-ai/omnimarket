# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Carry out one decided production rollback (OMN-28792).

def-B effect handler: ``handle`` takes the typed request and returns the typed
result. The node owns no clock, no bus and no cluster client of its own; the one
effect it has is injected as ``ProtocolProdRuntimePin`` so that "no cluster write
happened" is a thing a test can assert rather than a thing a reader has to trust.

The refusal order matters and is deliberate. ``allowed`` is checked first and
``rollback_target_digest`` second, and NEITHER check looks at why the gate decided
what it did. OMN-28791 AC3 guarantees a refusal carries no usable target, so the
second check is a belt-and-braces guard against a decision that contradicts itself,
not a re-derivation of the first.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from omnimarket.nodes.node_prod_rollback_execute_effect.models.model_prod_rollback_execute import (
    EnumProdRollbackExecuteOutcome,
    ModelProdRollbackExecuteRequest,
    ModelProdRollbackExecuteResult,
)
from omnimarket.nodes.node_prod_rollback_execute_effect.protocols import (
    ProtocolProdRuntimePin,
)

HANDLER_ID = "prod-rollback-execute-effect"


def split_digest(image: str) -> str | None:
    """The ``sha256:...`` part of a pinned image reference, or None when it is not pinned."""
    _, sep, digest = image.partition("@")
    if not sep or not digest.startswith("sha256:"):
        return None
    return digest


class KubectlProdRuntimePin:
    """Pins the production runtime Deployment to a digest and reads it back."""

    def __init__(
        self,
        kubeconfig: str,
        namespace: str,
        deployment: str,
        container: str,
        image_repository: str,
        *,
        timeout_seconds: int,
    ) -> None:
        self._kubeconfig = kubeconfig
        self._namespace = namespace
        self._deployment = deployment
        self._container = container
        self._image_repository = image_repository
        self._timeout = timeout_seconds

    def _run(self, *args: str) -> subprocess.CompletedProcess[str] | None:
        try:
            return subprocess.run(
                [
                    "kubectl",
                    "--kubeconfig",
                    self._kubeconfig,
                    "-n",
                    self._namespace,
                    *args,
                ],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    def pin_to_digest(self, digest: str, initiated_by: str) -> bool:
        """Set the container image to the repository at ``digest``. True when accepted."""
        image = f"{self._image_repository}@{digest}"
        done = self._run(
            "set",
            "image",
            f"deployment/{self._deployment}",
            f"{self._container}={image}",
            "--record=false",
        )
        if done is None or done.returncode != 0:
            return False
        rolled = self._run(
            "rollout", "status", f"deployment/{self._deployment}", "--timeout=300s"
        )
        return rolled is not None and rolled.returncode == 0

    def serving_digest(self) -> str | None:
        """The digest the production runtime's pods serve now, or None when unreadable."""
        read = self._run(
            "get",
            "pods",
            "-l",
            f"app={self._deployment}",
            "-o",
            "json",
        )
        if read is None or read.returncode != 0:
            return None
        try:
            payload: Any = json.loads(read.stdout)
        except (ValueError, TypeError):
            return None
        digests: set[str] = set()
        for pod in payload.get("items", []) or []:
            for status in (pod.get("status", {}) or {}).get(
                "containerStatuses", []
            ) or []:
                if status.get("name") != self._container:
                    continue
                pinned = split_digest(str(status.get("imageID") or ""))
                if pinned is not None:
                    digests.add(pinned)
        # One digest or nothing: a split fleet mid-rollout is not a verified rollback.
        if len(digests) != 1:
            return None
        return digests.pop()


__all__: list[str] = [
    "HANDLER_ID",
    "HandlerProdRollbackExecute",
    "execute_prod_rollback",
]


def _refuse(
    outcome: EnumProdRollbackExecuteOutcome,
    reason: str,
    target_digest: str | None,
) -> ModelProdRollbackExecuteResult:
    """A refusal that performed no cluster write.

    Centralized so every refusal states ``pin_attempted=False`` and
    ``rolled_back=False`` together; one without the other would read as a
    rollback that half happened.
    """
    return ModelProdRollbackExecuteResult(
        rolled_back=False,
        outcome=outcome,
        reason=reason,
        target_digest=target_digest,
        serving_digest=None,
        pin_attempted=False,
    )


def execute_prod_rollback(
    request: ModelProdRollbackExecuteRequest,
    prod: ProtocolProdRuntimePin,
) -> ModelProdRollbackExecuteResult:
    """Pin prod to the decision's target and read back that it serves exactly that."""

    # AC2: a refused decision performs no cluster write, whatever its outcome, and
    # the executor does not inspect that outcome to find out why.
    if not request.allowed:
        return _refuse(
            EnumProdRollbackExecuteOutcome.REFUSED_DECISION_NOT_ALLOWED,
            f"the gate refused this rollback ({request.gate_outcome}); nothing was written to production",
            None,
        )

    # AC3: no target means no write, even on a decision that says allowed. Such a
    # decision contradicts OMN-28791 AC3 and is refused rather than interpreted.
    target = request.rollback_target_digest
    if target is None:
        return _refuse(
            EnumProdRollbackExecuteOutcome.REFUSED_NO_ROLLBACK_TARGET,
            "the decision allows a rollback but names no target digest; nothing was written to production",
            None,
        )

    # AC1: the one cluster write.
    if not prod.pin_to_digest(target, request.initiated_by):
        return ModelProdRollbackExecuteResult(
            rolled_back=False,
            outcome=EnumProdRollbackExecuteOutcome.PIN_REFUSED,
            reason=f"production did not accept the pin to {target}",
            target_digest=target,
            serving_digest=None,
            pin_attempted=True,
        )

    serving = prod.serving_digest()
    if serving is None:
        # Fails closed: a readback that could not be taken is not a rollback that worked.
        return ModelProdRollbackExecuteResult(
            rolled_back=False,
            outcome=EnumProdRollbackExecuteOutcome.READBACK_UNAVAILABLE,
            reason=f"production was pinned to {target} but its serving digest could not be read back",
            target_digest=target,
            serving_digest=None,
            pin_attempted=True,
        )

    # AC5: a third digest fails loudly, naming both, rather than reporting success.
    if serving != target:
        return ModelProdRollbackExecuteResult(
            rolled_back=False,
            outcome=EnumProdRollbackExecuteOutcome.READBACK_DIGEST_MISMATCH,
            reason=f"production was pinned to {target} but is serving {serving}",
            target_digest=target,
            serving_digest=serving,
            pin_attempted=True,
        )

    return ModelProdRollbackExecuteResult(
        rolled_back=True,
        outcome=EnumProdRollbackExecuteOutcome.ROLLED_BACK,
        reason=f"production is serving the rollback target {target}",
        target_digest=target,
        serving_digest=serving,
        pin_attempted=True,
    )


class HandlerProdRollbackExecute:
    """def-B effect: carry out one decided production rollback."""

    def __init__(self, *, prod: ProtocolProdRuntimePin) -> None:
        self._prod = prod

    async def handle(
        self, request: ModelProdRollbackExecuteRequest
    ) -> ModelProdRollbackExecuteResult:
        """Carry out the decided rollback and report what production serves."""
        return execute_prod_rollback(request, self._prod)
