# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""List the undeclared ``cred_localinstall_`` rows of one host (OMN-21148).

A pure read over reference names. A local install row the store does not declare is a second
credential source the delegation route ignores; this read names it so the host's owner can see
it. Nothing is deleted or minted here, and no value is ever received.
"""

from __future__ import annotations

from omnimarket.nodes.node_host_credential_drift_compute.models.model_host_credential_drift import (
    EnumCredentialDriftVerdict,
    ModelCredentialDriftCommand,
    ModelCredentialDriftResult,
    ModelCredentialRowFinding,
)

LOCAL_INSTALL_PREFIX = "cred_localinstall_"
HOST_MISMATCH = "measurement host does not match the declaration host"


class HandlerHostCredentialDrift:
    """``handle(request) -> result``: WORKING, or NOT_WORKING with one finding per undeclared row."""

    def handle(
        self, request: ModelCredentialDriftCommand
    ) -> ModelCredentialDriftResult:
        if request.declared_host != request.measured_host:
            raise ValueError(HOST_MISMATCH)
        declared = set(request.declared_local_refs)
        findings = tuple(
            ModelCredentialRowFinding(
                secret_ref=ref,
                detail="local install row the store does not declare; the route ignores it",
            )
            for ref in sorted(set(request.measured_local_refs))
            if ref.startswith(LOCAL_INSTALL_PREFIX) and ref not in declared
        )
        return ModelCredentialDriftResult(
            correlation_id=request.correlation_id,
            host=request.declared_host,
            verdict=EnumCredentialDriftVerdict.NOT_WORKING
            if findings
            else EnumCredentialDriftVerdict.WORKING,
            findings=findings,
        )
