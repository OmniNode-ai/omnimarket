# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT handler: write generated node files to disk (tier-4a).

An EFFECT — it owns the filesystem I/O. It writes each generated file under the
command's ``target_root`` (refusing any path that escapes the root), reads every file back
after the last write, then echoes the accumulating ``ModelCodegenPipelineState``
with what it read. It decides nothing: a file that differs is reported as read,
and the orchestrator compares.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from omnimarket.codegen.models import (
    ModelFileWriteCommand,
)
from omnimarket.models.codegen_file_write.model_file_write_result import (
    ModelFileWriteResult,
    ModelWrittenFile,
)


def _read_back_sha256(target: Path) -> str:
    """Digest of the bytes now on disk; empty when the file cannot be read."""
    try:
        data = target.read_bytes()
    except OSError:
        return ""
    return "sha256:" + hashlib.sha256(data).hexdigest()


class HandlerCodegenFileWriter:
    """EFFECT: write the generated node's files under the target root."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def handle(self, command: ModelFileWriteCommand) -> ModelFileWriteResult:
        root = Path(command.target_root).resolve()
        written: list[tuple[str, Path]] = []
        for generated in command.files:
            target = (root / generated.relative_path).resolve()
            if root != target and root not in target.parents:
                raise ValueError(
                    "refusing to write outside target_root: "
                    f"{generated.relative_path!r}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(generated.content.encode("utf-8"))
            written.append((generated.relative_path, target))
        # Read only after the last write: a later file may have changed an
        # earlier one (two destinations that are one file on disk).
        entries = tuple(
            ModelWrittenFile(
                relative_path=relative_path,
                absolute_path=str(target),
                sha256=_read_back_sha256(target),
            )
            for relative_path, target in written
        )
        asked = command.state.spec.target_root
        return ModelFileWriteResult(
            state=command.state,
            written_paths=tuple(str(target) for _, target in written),
            entries=entries,
            asked_spec_root=asked,
            resolved_root=str(root),
            resolved_spec_root=str(Path(asked).resolve()) if asked else "",
        )


__all__ = ["HandlerCodegenFileWriter"]
