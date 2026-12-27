# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One claim of one unit id in its own OS process, stopped where the test needs it (OMN-28560).

``python claim_barrier_process.py <claim_root> <command_id> <go_fifo|-> <hold_fifo|->``

With a go FIFO, the process prints ``looked`` after its look at the claim found none, and
writes nothing until the FIFO is written. A process that has to wait for another's lock
prints ``blocked`` first. Both then print ``answer <answer>``; with a hold FIFO the process
stays alive, and its claim held, until that FIFO is written.
"""

from __future__ import annotations

import fcntl
import sys
from pathlib import Path
from types import SimpleNamespace

from omnimarket.nodes.node_lab_work_unit_effect.handlers import handler_unit_claim
from omnimarket.nodes.node_lab_work_unit_effect.models.model_unit_claim import (
    ModelUnitClaim,
    ModelUnitClaimRequest,
)

UNIT = "lw-unit-once-0001"


def _say(line: str) -> None:
    print(line, flush=True)


def _flock(descriptor: int, operation: int) -> None:
    """The real lock, saying so before it waits."""
    if not operation & fcntl.LOCK_NB:
        try:
            fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            _say("blocked")
    fcntl.flock(descriptor, operation)


def _main(root: str, command_id: str, go: str, hold: str) -> None:
    handler_unit_claim.fcntl = SimpleNamespace(
        flock=_flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB
    )
    if go != "-":
        look = handler_unit_claim.FileUnitClaims._read

        def look_then_wait(
            self: handler_unit_claim.FileUnitClaims, work_unit_id: str
        ) -> ModelUnitClaim | None:
            record = look(self, work_unit_id)
            if record is None:
                _say("looked")
                Path(go).read_bytes()
            return record

        handler_unit_claim.FileUnitClaims._read = look_then_wait
    request = ModelUnitClaimRequest(
        claim_root=root, work_unit_id=UNIT, digest="d", command_id=command_id
    )
    _say(f"answer {handler_unit_claim.HandlerUnitClaim().handle(request).answer}")
    if hold != "-":
        Path(hold).read_bytes()


if __name__ == "__main__":
    _main(*sys.argv[1:])
