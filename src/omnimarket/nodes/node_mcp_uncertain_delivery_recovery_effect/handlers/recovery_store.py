# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write-once files for the signed receipts and the recovery observations."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.models.model_uncertain_delivery_recovery import (
    ModelRecoveryObservation,
)


def _write_once(path: Path, data: bytes) -> bool:
    """Create ``path`` holding ``data``, whole or not at all. False if it exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
        return True
    finally:
        os.unlink(temporary)


class RecoveryStore:
    """Receipts are named by their own digest, observations by invocation id."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def receipt_path(self, receipt_sha256: str) -> Path:
        return self._root / "receipts" / f"{receipt_sha256}.json"

    def observation_path(self, invocation_id: str) -> Path:
        digest = hashlib.sha256(invocation_id.encode("utf-8")).hexdigest()
        return self._root / "observations" / f"{digest}.json"

    def save_receipt(self, receipt: bytes) -> str:
        digest = hashlib.sha256(receipt).hexdigest()
        path = self.receipt_path(digest)
        if not _write_once(path, receipt) and path.read_bytes() != receipt:
            raise RuntimeError(f"stored receipt {digest} no longer matches its digest")
        return digest

    def load_observation(self, invocation_id: str) -> ModelRecoveryObservation | None:
        path = self.observation_path(invocation_id)
        if not path.exists():
            return None
        return ModelRecoveryObservation.model_validate_json(path.read_bytes())

    def record_observation(self, observation: ModelRecoveryObservation) -> bool:
        return _write_once(
            self.observation_path(observation.invocation_id),
            observation.model_dump_json().encode("utf-8"),
        )
