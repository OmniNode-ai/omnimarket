# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Search ledger archive files by manifest, then by row."""

from __future__ import annotations

import hashlib

from omnimarket.models.ledger_day_archive import (
    MANIFEST_PREFIX,
    MANIFEST_SUFFIX,
    ModelLedgerArchiveFile,
    ModelLedgerArchiveRow,
    ModelLedgerArchiveSearchRequest,
    ModelLedgerArchiveSearchResult,
    ModelLedgerDayRows,
)
from omnimarket.nodes.node_ledger_archive_search_effect.container.container_ledger_archive_search import (
    ContainerLedgerArchiveSearch,
)
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink


class HandlerLedgerArchiveSearch:
    def _bind(
        self, request: ModelLedgerArchiveSearchRequest
    ) -> ContainerLedgerArchiveSearch:
        """The copy and the private key the request names; without them it raises."""
        if request.copy_dir is None or not request.age_recipient:
            raise ValueError("a search needs copy_dir and age_recipient")
        if request.age_identity_file is None or not request.age_identity_file.is_file():
            raise ValueError(
                "search refused: no private key on this host. An archive is opened "
                "only on the operator machine that holds the key; run the search "
                "there and name the key file in age_identity_file."
            )
        return ContainerLedgerArchiveSearch(
            sink=LocalDirArchiveSink(request.copy_dir.resolve()),
            cipher=AgeArchiveCipher(
                recipient=request.age_recipient,
                identity=request.age_identity_file.read_text(encoding="utf-8").strip(),
            ),
        )

    def handle(
        self, request: ModelLedgerArchiveSearchRequest
    ) -> ModelLedgerArchiveSearchResult:
        return self.run(request, self._bind(request))

    def run(
        self,
        request: ModelLedgerArchiveSearchRequest,
        bound: ContainerLedgerArchiveSearch,
    ) -> ModelLedgerArchiveSearchResult:
        """The same work with the effects given by the caller."""
        rows: list[ModelLedgerArchiveRow] = []
        unreadable: list[str] = []
        files_read = 0
        truncated = False
        # A list that cannot be read raises: it must never read as "not found".
        names = sorted(bound.sink.list_names(MANIFEST_PREFIX))
        for name in names:
            if not name.endswith(MANIFEST_SUFFIX):
                continue
            try:
                manifest = ModelLedgerArchiveFile.model_validate_json(
                    bound.sink.get(name).decode("utf-8")
                )
            except Exception:
                unreadable.append(name)
                continue
            if request.day is not None and manifest.day != request.day:
                continue
            if request.topic is not None and manifest.topic != request.topic:
                continue
            try:
                stored = bound.sink.get(manifest.object_name)
            except Exception:
                unreadable.append(manifest.object_name)
                continue
            if hashlib.sha256(stored).hexdigest() != manifest.object_sha256:
                unreadable.append(manifest.object_name)
                continue
            try:
                parsed = bound.parquet.parse(bound.cipher.decrypt(stored))
                opened = bound.parquet.handle(ModelLedgerDayRows(rows=parsed))
            except Exception:
                unreadable.append(manifest.object_name)
                continue
            # The first time the sealed file is opened: its rows must be the
            # ones the manifest lists.
            if (
                len(parsed) != manifest.rows
                or opened.content_sha256 != manifest.content_sha256
            ):
                unreadable.append(manifest.object_name)
                continue
            files_read += 1
            for row in parsed:
                if request.topic is not None and row.topic != request.topic:
                    continue
                if (
                    request.envelope_id is not None
                    and row.envelope_id != request.envelope_id
                ):
                    continue
                if (
                    request.correlation_id is not None
                    and row.correlation_id != request.correlation_id
                ):
                    continue
                if (
                    request.text is not None
                    and request.text.encode("utf-8") not in row.event_value
                ):
                    continue
                if request.limit is not None and len(rows) >= request.limit:
                    truncated = True
                    break
                rows.append(row)
            if truncated:
                break
        return ModelLedgerArchiveSearchResult(
            rows=rows, files_read=files_read, truncated=truncated, unreadable=unreadable
        )
