# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prepare an image without ever receiving an apply, release, pin or schedule port."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from omnimarket.handlers.lab_dev_build_reads import read_registry
from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_build import (
    ModelLabBuildIdentity,
    ModelLabBuildReceipt,
    ModelLabBuildRequest,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabBranchBuildPorts,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_build_evidence import (
        BuildEvidence,
    )


class UnconfirmedPushError(RuntimeError):
    """Push may have occurred. Only registry reconciliation is allowed."""


def _push_digest(tag: str, output: str) -> str:
    matches = list(
        re.finditer(
            rf"^{re.escape(tag)}: digest: (sha256:[a-f0-9]{{64}}) size: [0-9]+[ \t]*$",
            output,
            re.MULTILINE,
        )
    )
    if len(matches) != 1:
        raise UnconfirmedPushError("missing or ambiguous push digest")
    return matches[0].group(1)


class HandlerLabBranchBuild:
    """Serialize all image operations with the scheduled rollout."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._ports = container.get_service(LabBranchBuildPorts)

    def handle(self, request: ModelLabBuildRequest) -> ModelLabBuildReceipt:
        with self._ports.lock():
            return self._locked(request)

    def _locked(self, request: ModelLabBuildRequest) -> ModelLabBuildReceipt:
        ledger = self._ports.evidence(request.request_id)
        record = ledger.load()
        if record is None:
            record = self._prepare(request, ledger)
        if (
            record.identity.request != request
            or record.identity.repository != self._ports.destination
            or record.tag != f"{self._ports.prefix}-{record.fingerprint}"
            or build_time(record.tag) is not None
        ):
            raise ValueError("request identity conflict")
        if record.push_digest is None:
            raise UnconfirmedPushError("previous push requires reconciliation")
        try:
            if record.push_digest == request.base_digest:
                raise ValueError("push returned the unchanged base")
            self._observe(record.tag, record.push_digest, expected_head=request.head)
            if record.phase == "built":
                return record
            verified = ModelLabBuildReceipt.model_validate(
                {
                    **record.model_dump(),
                    "phase": "built",
                    "manifest_digest": record.push_digest,
                }
            )
            ledger.save(verified)
            return verified
        except (OSError, RuntimeError, ValueError) as error:
            raise UnconfirmedPushError(
                "registry readback unavailable or inconsistent"
            ) from error

    def _observe(
        self, tag: str, digest: str, *, expected_head: str | None = None
    ) -> None:
        for ref in (tag, digest):
            if (
                self._ports.registry.manifest_digest(
                    self._ports.repository,
                    ref,
                    expected_head=expected_head if ref == digest else None,
                    require_base=ref == digest and expected_head is None,
                )
                != digest
            ):
                raise ValueError("manifest digest mismatch")

    def _prepare(
        self, request: ModelLabBuildRequest, ledger: BuildEvidence
    ) -> ModelLabBuildReceipt:
        identity = ModelLabBuildIdentity(
            request=request,
            installer_revision=self._ports.builder.installer_revision(),
            repository=self._ports.destination,
        )
        fingerprint = identity.fingerprint()
        tag = f"{self._ports.prefix}-{fingerprint}"
        if build_time(tag) is not None:
            raise ValueError("automatic rollout tag forbidden")
        intent = ModelLabBuildReceipt(
            identity=identity,
            fingerprint=fingerprint,
            tag=tag,
            dev_commits_absent=0,
            phase="push_intent",
        )
        if (
            request.base_tag
            != read_registry(self._ports.registry, self._ports.repository).base_tag
        ):
            raise ValueError("base tag mismatch")
        self._observe(request.base_tag, request.base_digest)
        if tag in self._ports.registry.tags(self._ports.repository):
            raise ValueError("existing image without a matching receipt")
        self._ports.builder.build_pinned(
            request,
            f"{self._ports.destination}:{tag}",
            f"{self._ports.destination}@{request.base_digest}",
            self._ports.timeout,
        )
        if tag in self._ports.registry.tags(self._ports.repository):
            raise ValueError("destination occupied during build")
        ledger.save(intent)
        try:
            result = self._ports.builder.push(
                f"{self._ports.destination}:{tag}", self._ports.timeout
            )
            digest = _push_digest(tag, result.output)
            pushed = ModelLabBuildReceipt.model_validate(
                {**intent.model_dump(), "phase": "pushed", "push_digest": digest}
            )
            ledger.save(pushed)
            return pushed
        except (RuntimeError, OSError, ValueError) as error:
            raise UnconfirmedPushError("registry push outcome unconfirmed") from error
