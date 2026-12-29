# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real seams of the off-site database copy (OMN-28366): the age cipher and the two stores.

The age identity is derived from one random value the secret store generated (``generated_keys`` entry
``lab_db_offsite_copy_key``), so the only thing to keep is that stored value: the same value gives the same identity,
and the standard ``age`` tool reads the files with it.

The bucket store never asks to read, list or delete, and every object is written with ``If-None-Match: *``: its
login may only create. A multipart upload that fails is left for the bucket's own rule to clear, because the login
may not abort it either.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import IO, Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    ModelOffsiteObject,
    ModelOffsiteOverlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolByteSink,
)

_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_IDENTITY_PREFIX = "age-secret-key-"
_DERIVATION = b"omninode database offsite copy, age x25519, v1"


def _bech32(prefix: str, data: bytes) -> str:
    """BIP-173 bech32, the encoding of an age identity."""
    values: list[int] = []
    acc = bits = 0
    for byte in data:
        acc = (acc << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            values.append((acc >> bits) & 31)
    if bits:
        values.append((acc << (5 - bits)) & 31)
    expanded = [ord(c) >> 5 for c in prefix] + [0] + [ord(c) & 31 for c in prefix]
    chk = 1
    for value in expanded + values + [0] * 6:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ value
        for i, gen in enumerate(
            (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
        ):
            chk ^= gen if (top >> i) & 1 else 0
    chk ^= 1
    checksum = [(chk >> 5 * (5 - i)) & 31 for i in range(6)]
    return prefix + "1" + "".join(_BECH32[v] for v in values + checksum)


class AgeStreamCipher:
    """age X25519 over streams; the identity comes from the stored key and is never written anywhere."""

    def __init__(self, stored_key: str) -> None:
        import pyrage

        if not stored_key.strip():
            raise CopyStepError("cipher", "the stored encryption key is absent")
        raw = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=_DERIVATION
        ).derive(stored_key.strip().encode())
        self._identity = pyrage.x25519.Identity.from_str(
            _bech32(_IDENTITY_PREFIX, raw).upper()
        )

    def encrypt(self, source: IO[bytes], sink: ProtocolByteSink) -> None:
        import pyrage

        pyrage.encrypt_io(source, sink, [self._identity.to_public()])

    def decrypt(self, source: IO[bytes], sink: IO[bytes]) -> None:
        import pyrage

        pyrage.decrypt_io(source, sink, [self._identity])


class _Counted:
    """A write-only stream that counts and digests what passes, handing full blocks to ``flush_block``."""

    def __init__(
        self, block_bytes: int, flush_block: Callable[[bytes], object]
    ) -> None:
        self._block = block_bytes
        self._flush_block = flush_block
        self.buffer = bytearray()
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        self.buffer += data
        self.size += len(data)
        self.digest.update(data)
        while len(self.buffer) >= self._block:
            self._flush_block(bytes(self.buffer[: self._block]))
            del self.buffer[: self._block]
        return len(data)

    def flush(self) -> None:
        return None


def _safe(name: str) -> PurePosixPath:
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise CopyStepError("transfer", "an object name leaves the store")
    return rel


class S3OffsiteStore:
    """Create-only objects under ``s3://bucket/prefix``. ``client`` is a boto3 S3 client."""

    def __init__(self, overlay: ModelOffsiteOverlay, client: Any) -> None:
        self._o = overlay
        self._s3 = client

    def put(
        self, name: str, produce: Callable[[ProtocolByteSink], object]
    ) -> ModelOffsiteObject:
        key = f"{self._o.prefix}/{_safe(name).as_posix()}"
        upload: dict[str, str] = {}
        parts: list[dict[str, object]] = []

        def send_part(block: bytes) -> None:
            if not upload:
                upload["id"] = self._s3.create_multipart_upload(
                    Bucket=self._o.bucket, Key=key, StorageClass=self._o.storage_class
                )["UploadId"]
            number = len(parts) + 1
            done = self._s3.upload_part(
                Bucket=self._o.bucket,
                Key=key,
                UploadId=upload["id"],
                PartNumber=number,
                Body=block,
            )
            parts.append({"ETag": done["ETag"], "PartNumber": number})

        stream = _Counted(self._o.part_bytes, send_part)
        try:
            produce(stream)
            if not upload:
                self._s3.put_object(
                    Bucket=self._o.bucket,
                    Key=key,
                    Body=bytes(stream.buffer),
                    StorageClass=self._o.storage_class,
                    IfNoneMatch="*",
                )
            else:
                if stream.buffer:
                    send_part(bytes(stream.buffer))
                self._s3.complete_multipart_upload(
                    Bucket=self._o.bucket,
                    Key=key,
                    UploadId=upload["id"],
                    MultipartUpload={"Parts": parts},
                    IfNoneMatch="*",
                )
        except CopyStepError:
            raise
        except Exception as exc:
            # the error's text may echo a request, so only its type is carried
            raise CopyStepError(
                "transfer", f"{name} was not stored: {type(exc).__name__}"
            ) from exc
        return ModelOffsiteObject(
            name=name, bytes=stream.size, sha256=stream.digest.hexdigest()
        )


class DirectoryOffsiteStore:
    """The same create-only store on a local directory, for a restore drill that sends nothing out."""

    def __init__(self, directory: Path) -> None:
        self._root = directory

    def put(
        self, name: str, produce: Callable[[ProtocolByteSink], object]
    ) -> ModelOffsiteObject:
        path = self._root.joinpath(*_safe(name).parts)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with path.open("xb") as handle:
                stream = _Counted(1 << 20, handle.write)
                produce(stream)
                handle.write(bytes(stream.buffer))
        except OSError as exc:
            raise CopyStepError(
                "transfer", f"{name} was not stored: {type(exc).__name__}"
            ) from exc
        return ModelOffsiteObject(
            name=name, bytes=stream.size, sha256=stream.digest.hexdigest()
        )
