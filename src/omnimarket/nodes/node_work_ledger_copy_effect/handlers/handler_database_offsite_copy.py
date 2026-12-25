# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Encrypt every file of a finished dump directory and write it off site, new objects only (OMN-28366).

The dump step writes a file named ``finished`` after its last dump; a directory without it is refused, so a cut dump
is never stored as a copy. The ``COMPLETE`` object is written last, after every file and the encrypted manifest:
the alarm on the far side counts that object alone, so a run that died part way reads as a missing day.
"""

from __future__ import annotations

import io
import json
from functools import partial
from pathlib import Path

from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    EnumOffsiteOutcome,
    ModelOffsiteObject,
    ModelOffsiteRequest,
    ModelOffsiteResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolOffsiteStore,
    ProtocolStreamCipher,
)

DUMP_FINISHED_NAME = "finished"
MANIFEST_NAME = "manifest.json.age"
COMPLETE_NAME = "COMPLETE"
SUFFIX = ".age"


class HandlerDatabaseOffsiteCopy:
    def __init__(
        self, *, store: ProtocolOffsiteStore, cipher: ProtocolStreamCipher
    ) -> None:
        self._store = store
        self._cipher = cipher

    def handle(self, request: ModelOffsiteRequest) -> ModelOffsiteResult:
        root = Path(request.source_dir)

        def end(
            outcome: EnumOffsiteOutcome,
            detail: str,
            objects: tuple[ModelOffsiteObject, ...] = (),
        ) -> ModelOffsiteResult:
            return ModelOffsiteResult(
                run_id=request.run_id, outcome=outcome, detail=detail, objects=objects
            )

        if not (root / DUMP_FINISHED_NAME).is_file():
            return end(
                EnumOffsiteOutcome.REFUSED_UNFINISHED_DUMP,
                f"{DUMP_FINISHED_NAME} is not in the dump directory",
            )
        files = sorted(p for p in root.rglob("*") if p.is_file())
        stored: list[ModelOffsiteObject] = []
        try:
            for path in files:
                name = path.relative_to(root).as_posix() + SUFFIX
                with path.open("rb") as source:
                    stored.append(
                        self._store.put(
                            f"{request.run_id}/{name}",
                            partial(self._cipher.encrypt, source),
                        )
                    )
            manifest = json.dumps(
                [item.model_dump() for item in stored], separators=(",", ":")
            ).encode()
            stored.append(
                self._store.put(
                    f"{request.run_id}/{MANIFEST_NAME}",
                    lambda sink: self._cipher.encrypt(io.BytesIO(manifest), sink),
                )
            )
            marker = json.dumps(
                {
                    "run_id": request.run_id,
                    "objects": len(stored),
                    "bytes": sum(item.bytes for item in stored),
                }
            ).encode()
            self._store.put(
                f"{request.run_id}/{COMPLETE_NAME}", lambda sink: sink.write(marker)
            )
        except CopyStepError as exc:
            return end(EnumOffsiteOutcome.WRITE_FAILED, str(exc), tuple(stored))
        return end(
            EnumOffsiteOutcome.COPIED, f"{len(stored)} objects stored", tuple(stored)
        )
