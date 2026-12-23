# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Injected effects of the gated runtime sync. Each one fails closed: an
unreadable fact is reported as unknown (None, or a raised unavailable error),
never as a passing value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.models import (
    EnumProdHealth,
    ModelCheckoutFacts,
    ModelMainMergeReceipt,
    ModelStagingGreenReport,
    ModelSyncWait,
)


class FactUnavailableError(Exception):
    """A fact the gate needs could not be read. The gate refuses on it."""


class ProtocolClock(Protocol):
    def now(self) -> datetime: ...


class ProtocolHealthProbe(Protocol):
    """Probes the namespace the sync mutates. UNKNOWN when indeterminate."""

    def probe(self) -> EnumProdHealth: ...


class ProtocolGrantAnchor(Protocol):
    """The grant registry bytes, read at the deploy branch. Raises FactUnavailableError."""

    def fetch(self) -> bytes: ...


class ProtocolStagingGreenSource(Protocol):
    """The staging-green bar report resolved for this dispatch, or None when absent."""

    def report(self) -> ModelStagingGreenReport | None: ...


class ProtocolCheckout(Protocol):
    """Facts read from the checked-out infrastructure tree the sync will deploy."""

    def facts(self) -> ModelCheckoutFacts: ...


class ProtocolMainReceipts(Protocol):
    """The merged pull request behind a main commit. Raises FactUnavailableError."""

    def read(self, revision: str) -> ModelMainMergeReceipt: ...


class ProtocolLiveRuntime(Protocol):
    def live_runtime_image(self) -> str | None:
        """The image the runtime Deployment in the production namespace runs now, or None."""
        ...

    def runtime_pod_images(self) -> Sequence[str] | None:
        """Every runtime container image in the production namespace pods, or None."""
        ...


class ProtocolImageTags(Protocol):
    def tags(self, repository: str, digest: str) -> Sequence[str] | None:
        """The registry tags on one digest; None when the registry cannot be read."""
        ...


class ProtocolArgoApplication(Protocol):
    def read_application(self) -> Mapping[str, Any] | None: ...

    def start_sync(self, revision: str, initiated_by: str) -> bool: ...

    def wait_synced(self, revision: str, timeout_seconds: int) -> ModelSyncWait: ...


__all__ = [
    "FactUnavailableError",
    "ProtocolArgoApplication",
    "ProtocolCheckout",
    "ProtocolClock",
    "ProtocolGrantAnchor",
    "ProtocolHealthProbe",
    "ProtocolImageTags",
    "ProtocolLiveRuntime",
    "ProtocolMainReceipts",
    "ProtocolStagingGreenSource",
]
