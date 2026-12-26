# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The encrypted copy of the rows one delete returned, read back equal before that delete is committed (OMN-28366).

The rows are the ``to_jsonb`` text of exactly the rows the delete removed, inside its open transaction, so the archive
and the removal cannot name different rows. They are stored as gzip JSON Lines encrypted with age, under the sink and
codec the topic archive already uses. Restore: decrypt, decompress, and insert each line with
``jsonb_populate_record``.
"""

from __future__ import annotations

import datetime as dt
import gzip
from pathlib import Path

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.inference.secret_store_resolver import (
    _configured_secret_store,
    resolve_api_key_loop_safe,
)
from omnimarket.nodes.node_retention_cleanup.models.model_table_limit import (
    ModelTableLimit,
)
from omnimarket.topic_archive.codec import gzip_deterministic, sha256_hex
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink


class ArchiveRefusedError(RuntimeError):
    """No usable archive: the removal is not committed. The message carries no key or row content."""


def resolve_archive_identity(ref: str) -> str:
    """The age identity the declared secret reference names, through the lane's secret store."""
    store = _configured_secret_store() or LocalByokCredentialStore()
    value = resolve_api_key_loop_safe(ref, store=store, required=True)
    return "" if value is None else value.get_secret_value()


class RemovedRowsArchive:
    """One table's archive."""

    def __init__(
        self, table: str, sink: LocalDirArchiveSink, cipher: AgeArchiveCipher
    ) -> None:
        self._table = table
        self._sink = sink
        self._cipher = cipher

    def keep(self, rows: list[str]) -> None:
        """Write ``rows``, read them back and compare; raise ``ArchiveRefusedError`` unless they are equal."""
        if not rows:
            return
        plain = ("\n".join(rows) + "\n").encode("utf-8")
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        name = (
            f"{self._table}/{stamp}-{len(rows)}-{sha256_hex(plain)[:16]}.jsonl.gz.age"
        )
        try:
            self._sink.put(name, self._cipher.encrypt(gzip_deterministic(plain)))
            held = gzip.decompress(self._cipher.decrypt(self._sink.get(name)))
        except Exception as exc:
            raise ArchiveRefusedError(
                f"{name}: write or read back failed ({type(exc).__name__})"
            ) from None
        if held != plain:
            raise ArchiveRefusedError(
                f"{name}: read back differs from the rows removed"
            )


def open_archive(table: str, limit: ModelTableLimit) -> RemovedRowsArchive:
    """The archive ``limit`` declares; refused when a field is unset, the folder is absent or the key does not load."""
    if not (
        limit.archive_dir and limit.archive_recipient and limit.archive_identity_ref
    ):
        raise ArchiveRefusedError(
            "no encrypted archive is set: archive_dir, archive_recipient and archive_identity_ref are all needed"
        )
    folder = Path(limit.archive_dir)
    # Never created here: a folder that is not there may be an unmounted volume.
    if not folder.is_dir():
        raise ArchiveRefusedError("the archive folder does not exist")
    try:
        cipher = AgeArchiveCipher(
            recipient=limit.archive_recipient,
            identity=resolve_archive_identity(limit.archive_identity_ref),
        )
    except Exception as exc:
        raise ArchiveRefusedError(
            f"the archive key did not load ({type(exc).__name__})"
        ) from None
    return RemovedRowsArchive(table, LocalDirArchiveSink(folder), cipher)
