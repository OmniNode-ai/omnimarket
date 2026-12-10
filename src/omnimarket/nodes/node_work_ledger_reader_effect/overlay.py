# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_work_ledger_reader_effect: every deployment fact, none in code.

Found at ``<root>/node_work_ledger_reader_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``, or at the file ``ONEX_LEDGER_READER_OVERLAY`` names. The package
ships ``overlay.example.yaml`` with the in-memory route. No key has a default.

The overlay is also a declared setting of node_overlay_setting_set_effect (OMN-17427): a process whose
bootstrap inputs declare a settings store reads the document from it, and a store with no record of the
overlay leaves the file in force. A declared store that does not answer refuses; it never reads as absent.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import ModelReaderOverlay

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_work_ledger_reader_effect"
OVERLAY_FILE_ENV = "ONEX_LEDGER_READER_OVERLAY"


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelReaderOverlay:
    return load_structured_overlay(
        NODE_NAME, ModelReaderOverlay, environ, file_env=OVERLAY_FILE_ENV, store=store
    )


def load_declared_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelReaderOverlay:
    """The overlay as the process's declared settings store holds it, else the file."""
    env = os.environ if environ is None else environ
    return load_overlay(env, store=resolve_declared_overlay_store(env))
