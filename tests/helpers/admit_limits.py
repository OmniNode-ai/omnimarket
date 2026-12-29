# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The admission limits a test judges a host by, and a settings store holding a document of them (OMN-28225).

The live limits are only in the settings store. These are a test's own values, never a fallback for live code.
"""

from __future__ import annotations

ADMIT_LIMITS: dict[str, float] = {
    "max_load_per_core": 1.5,
    "max_cpu_psi": 60.0,
    "max_io_psi": 40.0,
    "max_swap_out_kb_s": 100000.0,
    "headroom_gb": 2.0,
}
ADMIT_DOCUMENT: dict[str, object] = {"admit": ADMIT_LIMITS}


class AdmitStore:
    """A settings store holding one document for the limits' overlay id; an exception stands for a store that fails."""

    def __init__(self, document: object) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "node_host_capability_compute"
        if isinstance(self.document, Exception):
            raise self.document
        if self.document is None:
            return None
        return {"document": self.document}


class AnyHostLaneMemory:
    """A test's lane memory record that holds the same row for every host (OMN-20199).

    The model is imported on use, so this module still loads on a base that has no such model.
    """

    def for_host(self, name: str) -> object:
        from omnimarket.models.model_operating_limits import ModelLaneGuardHostMemory

        return ModelLaneGuardHostMemory(
            default_mem_bytes=8 * 1024**3,
            max_mem_bytes=32 * 1024**3,
            hostnames=(),
        )
