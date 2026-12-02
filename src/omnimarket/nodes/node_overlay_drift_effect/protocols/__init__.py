# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_overlay_drift_effect: where the overlays come from and who validates them."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from omnimarket.nodes.node_overlay_drift_effect.models.model_overlay_drift import (
    ModelOverlayPin,
    ModelRuntimeValidation,
    ModelStoreDocument,
)


class OverlayHomeError(RuntimeError):
    """The home could not be read (its pins, its overlay list or one overlay file)."""


class PinHistoryError(RuntimeError):
    """The pin history could not be read (no clone, or git could not answer)."""


class RuntimeValidatorError(RuntimeError):
    """The runtime could not answer: no interpreter, a timeout, or an answer that is not typed."""


class RuntimeRevisionError(RuntimeError):
    """The runtime's revision could not be read, or its source tree could not be exported."""


class StoreDocumentsError(RuntimeError):
    """The settings store could not be read."""


class ProtocolOverlayHome(Protocol):
    """Read-only view of the overlay home. A read that fails raises ``OverlayHomeError``."""

    def pins(self) -> tuple[ModelOverlayPin, ...]: ...

    def overlay_ids(self) -> tuple[str, ...]:
        """Every overlay id the home holds, sorted."""
        ...

    def text(self, overlay_id: str) -> str: ...

    def revision(self) -> str:
        """The commit the home is at, or ``unknown``."""
        ...


class ProtocolRuntimeValidator(Protocol):
    """Validate overlay texts through the models one runtime has installed."""

    def validate(
        self, entries: tuple[tuple[ModelOverlayPin, str], ...]
    ) -> ModelRuntimeValidation:
        """Each (pin, overlay text) through the pin's model; raises ``RuntimeValidatorError``."""
        ...


class ProtocolStoreDocuments(Protocol):
    """The current document of each overlay the settings store is declared to hold."""

    def documents(self) -> tuple[ModelStoreDocument, ...]:
        """One entry per declared overlay the store holds; raises ``StoreDocumentsError`` when the store cannot be read."""
        ...

    def absent(self) -> tuple[str, ...]:
        """The declared overlay ids the store holds no document of (read by ``documents`` just before)."""
        ...


__all__ = [
    "OverlayHomeError",
    "ProtocolOverlayHome",
    "ProtocolPinHistory",
    "ProtocolRevisionTree",
    "ProtocolRuntimeRevision",
    "ProtocolRuntimeValidator",
    "ProtocolStoreDocuments",
    "RuntimeRevisionError",
    "RuntimeValidatorError",
    "StoreDocumentsError",
]


class ProtocolPinHistory(Protocol):
    """Which pinned omnimarket revisions the merged branch does not hold."""

    def unmerged(self, revisions: tuple[str, ...]) -> frozenset[str]:
        """The subset of ``revisions`` that is not an ancestor of the merged branch."""
        ...


class ProtocolRuntimeRevision(Protocol):
    """The omnimarket revision the running runtime says it was built from."""

    def read(self) -> str:
        """A full commit id; raises ``RuntimeRevisionError`` when the runtime does not say."""
        ...


class ProtocolRevisionTree(Protocol):
    """Omnimarket's source tree at one revision."""

    def materialize(self, revision: str, into: Path) -> Path:
        """Put ``src`` of ``revision`` under ``into`` and return its path.

        Raises ``RuntimeRevisionError`` when the revision is not held or cannot be exported.
        """
        ...
