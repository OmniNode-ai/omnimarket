# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fixtures: the store's record of the lab host table and the copy a host has loaded, in memory.

A test breaks one thing by name: the host holds an older version, or a side cannot be read.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.model_host_table_copies_drift import ModelCopyVersion
from omnimarket.nodes.node_host_table_copies_drift_compute.handlers.handler_host_table_copies_drift import (
    HandlerHostTableCopiesDrift,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.overlay import (
    ModelHostTableCopiesDriftOverlay,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.protocols import (
    LOADED_COPY,
    STORE_RECORD,
    CopyReadError,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_table_copies_drift_compute"
)
EXAMPLE = NODE / "overlay.example.yaml"
RUN_AT = datetime(2026, 11, 7, 6, 40, tzinfo=UTC)
HOST = "example-host"
CURRENT = ModelCopyVersion(revision=7, digest="a" * 64)
OLDER = ModelCopyVersion(revision=6, digest="b" * 64)


def overlay_document() -> dict[str, Any]:
    """The shipped example overlay."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    return document


def overlay() -> ModelHostTableCopiesDriftOverlay:
    return ModelHostTableCopiesDriftOverlay.model_validate(overlay_document())


class InMemoryCopySource:
    """Versions held in memory. ``read_errors`` injects an unreadable side by name."""

    def __init__(self, versions: Mapping[str, ModelCopyVersion]) -> None:
        self.versions = dict(versions)
        self.read_errors: dict[str, str] = {}

    def version(self, name: str) -> ModelCopyVersion:
        if name in self.read_errors:
            raise CopyReadError(f"{name}: {self.read_errors[name]}")
        if name not in self.versions:
            raise CopyReadError(f"{name}: no-such-side")
        return self.versions[name]


class World:
    """The host holds the record's version until a test breaks one thing."""

    def __init__(self) -> None:
        self.versions = {STORE_RECORD: CURRENT, LOADED_COPY: CURRENT}
        self.source_errors: dict[str, str] = {}

    # Named breaks -------------------------------------------------------------------------
    def break_hold_an_older_version(self) -> None:
        self.versions[LOADED_COPY] = OLDER

    def break_make_a_side_unreadable(
        self, side: str = LOADED_COPY, cause: str = "no-snapshot"
    ) -> None:
        self.source_errors[side] = cause

    # Backends ---------------------------------------------------------------------------
    def source(self) -> InMemoryCopySource:
        source = InMemoryCopySource(self.versions)
        source.read_errors = dict(self.source_errors)
        return source

    def handler(self, ledger: InMemoryLedger | None) -> HandlerHostTableCopiesDrift:
        return HandlerHostTableCopiesDrift(
            overlay=overlay(),
            host=HOST,
            source=self.source(),
            appender=ledger,
            clock=lambda: RUN_AT,
        )
