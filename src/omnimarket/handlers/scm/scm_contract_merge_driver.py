# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket contract merge of a contract heal, through the merge node's git merge driver entry (OMN-27684).

The driver is node_ticket_contract_merge_compute's public command line (``%O %A %B %P``), so the heal shares the merge
without importing another node's handler or models.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from omnimarket.models.model_contract_heal_conflict import ContractMerge

DRIVER_MODULE = (
    "omnimarket.nodes.node_ticket_contract_merge_compute.runtime_ticket_contract_merge"
)


class ContractMergeDriver:
    """Run one three-way contract merge in a scratch directory."""

    def __init__(self, *, timeout_s: float) -> None:
        self.timeout_s = timeout_s

    def merge(
        self, *, base_text: str, current_text: str, incoming_text: str, source: str
    ) -> ContractMerge:
        """The merged text or the driver's refusals; raises when the driver itself failed."""
        with tempfile.TemporaryDirectory() as scratch:
            sides = (base_text, current_text, incoming_text)
            paths = [Path(scratch) / name for name in ("base", "current", "incoming")]
            for path, text in zip(paths, sides, strict=True):
                path.write_text(text, encoding="utf-8")
            done = subprocess.run(
                [sys.executable, "-m", DRIVER_MODULE, *map(str, paths), source],
                cwd=scratch,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                check=False,
            )
            if done.returncode == 0:
                return ContractMerge(paths[1].read_text(encoding="utf-8"))
        if done.returncode == 1 and done.stderr.startswith(f"{source}: "):
            return ContractMerge(None, "; ".join(done.stderr.splitlines()))
        raise RuntimeError(
            f"contract merge driver exited {done.returncode}: {done.stderr.strip()[-200:]}"
        )
