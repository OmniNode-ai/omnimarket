# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two sides on a host, both answered by the store reader's own handler."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from omnimarket.models.model_host_table_copies_drift import ModelCopyVersion
from omnimarket.nodes.node_host_table_copies_drift_compute.overlay import (
    COMPARED_OVERLAY_ID,
    ModelHostTableCopiesDriftOverlay,
    load_store_read_overlay,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.protocols import (
    STORE_RECORD,
    CopyReadError,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    build_handler,
)


class HostCopySource:
    """The store's newest record and the snapshot this host holds of it."""

    def __init__(
        self, overlay: ModelHostTableCopiesDriftOverlay, environ: Mapping[str, str]
    ) -> None:
        self._host_env = overlay.ledger_append.host_env
        self._environ = environ

    def version(self, name: str) -> ModelCopyVersion:
        try:
            settings = load_store_read_overlay(self._environ)
            host = self._environ.get(self._host_env, "")
            reader = build_handler(
                settings, {**self._environ, settings.host_name_env: host}
            )
            if name == STORE_RECORD:
                record = asyncio.run(reader.store_record(COMPARED_OVERLAY_ID))
                if record is None:
                    raise CopyReadError("no-record")
                revision, digest = record.revision or None, record.digest
            else:
                revision, digest = reader.loaded_version(COMPARED_OVERLAY_ID)
        except Exception as exc:
            cause = str(exc) if isinstance(exc, CopyReadError) else type(exc).__name__
            raise CopyReadError(f"{name}: {cause}") from None
        return ModelCopyVersion(revision=revision, digest=digest)
