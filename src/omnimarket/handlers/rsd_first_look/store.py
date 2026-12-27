# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write-once store of first looks, under a given root (OMN-28620)."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from omnimarket.models.model_rsd_first_look import ModelFirstLookRecord


class FirstLookStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _folder(self, ticket_id: str, assignment_revision: str) -> Path:
        digest = hashlib.sha256(str(assignment_revision).encode("utf-8")).hexdigest()
        return self.root / str(ticket_id) / digest

    def first(
        self, ticket_id: str, assignment_revision: str
    ) -> ModelFirstLookRecord | None:
        path = self._folder(ticket_id, assignment_revision) / "first.json"
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        return ModelFirstLookRecord.model_validate_json(data)

    def claim(self, record: ModelFirstLookRecord) -> bool:
        folder = self._folder(record.ticket_id, record.assignment_revision)
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / "first.json"
        fd, temp_name = tempfile.mkstemp(dir=folder)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(record.model_dump_json().encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temp_path, destination)
            except FileExistsError:
                return False
            return True
        finally:
            temp_path.unlink(missing_ok=True)

    def later(
        self, ticket_id: str, assignment_revision: str
    ) -> tuple[ModelFirstLookRecord, ...]:
        path = self._folder(ticket_id, assignment_revision) / "later.jsonl"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        records: list[ModelFirstLookRecord] = []
        for line in text.splitlines():
            if line.strip():
                records.append(ModelFirstLookRecord.model_validate_json(line))
        return tuple(records)

    def append_later(self, record: ModelFirstLookRecord) -> None:
        folder = self._folder(record.ticket_id, record.assignment_revision)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "later.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json())
            handle.write("\n")

    def records(self) -> tuple[ModelFirstLookRecord, ...]:
        if not self.root.is_dir():
            return ()
        folders: list[Path] = []
        for path in self.root.rglob("*"):
            if path.is_dir():
                folders.append(path)
        folders.sort(key=lambda path: str(path))
        result: list[ModelFirstLookRecord] = []
        for folder in folders:
            first_path = folder / "first.json"
            if first_path.is_file():
                result.append(
                    ModelFirstLookRecord.model_validate_json(first_path.read_bytes())
                )
            later_path = folder / "later.jsonl"
            if later_path.is_file():
                for line in later_path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        result.append(ModelFirstLookRecord.model_validate_json(line))
        return tuple(result)
