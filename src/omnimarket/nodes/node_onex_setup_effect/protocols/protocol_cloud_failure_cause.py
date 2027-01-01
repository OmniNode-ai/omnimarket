# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says why a cloud task that ran has failed."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Protocol, runtime_checkable

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.nodes.node_onex_setup_effect.models.model_cloud_failure_cause import (
    ModelCloudFailureCause,
    ModelCloudFailureCauseRequest,
)

__all__ = ["ProtocolCloudFailureCause"]


@runtime_checkable
class ProtocolCloudFailureCause(Protocol):
    """Says why a cloud task that ran has failed."""

    def handle(self, request: ModelCloudFailureCauseRequest) -> ModelCloudFailureCause:
        """The cause of this request, with what onex says about it."""

    def of_receipt(
        self,
        receipt: ModelCloudDelegationReceipt,
        gateway: str,
        shown: ModelCloudDelegationReceipt,
    ) -> ModelCloudFailureCause:
        """The cause that a receipt holds."""

    def of_document(
        self, document: Mapping[str, object], where: str
    ) -> ModelCloudFailureCause:
        """The cause that an onex document holds."""

    def without_options(
        self, lines: Iterable[str], known: Collection[str]
    ) -> list[str]:
        """The lines without a sentence that names an option which is not known."""
