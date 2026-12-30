# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lock on a key that goes to one computer, and the code the person types (OMN-28737).

No cryptography of our own: the lock is HPKE (RFC 9180) from ``cryptography``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite

from omnimarket.nodes.node_key_to_computer_effect.models.model_key_lock import (
    ModelKeyToLock,
    ModelLockedKey,
)

_SUITE = Suite(KEM.X25519, KDF.HKDF_SHA256, AEAD.AES_256_GCM)
_LOCK_VERSION = "onex-key-to-computer-v1"
_CODE_VERSION = b"onex-key-to-computer-code-v1"
#: No vowels and no look-alikes, so a code never reads as a word or as digits.
_LETTERS = "BCDFGHJKLMNPQRSTVWXZ"
#: How a person reads the code; each "?" is one letter.
_CODE_FORM = "????-????"


class HandlerKeyLock:
    """Locks a key so that only one computer can open it."""

    def handle(self, request: ModelKeyToLock) -> ModelLockedKey:
        info = self.bound_text(
            environment=request.environment,
            account=request.account,
            request_id=request.request_id,
            provider=request.provider,
        )
        key = request.key.get_secret_value()
        return ModelLockedKey(
            sealed_key=self._lock(key, self.from_text(request.public_key), info)
        )

    @staticmethod
    def _lock(key: str, public_key: bytes, info: bytes) -> str:
        public = X25519PublicKey.from_public_bytes(public_key)
        sealed = _SUITE.encrypt(key.encode("utf-8"), public, info)
        return base64.urlsafe_b64encode(sealed).rstrip(b"=").decode("ascii")

    @staticmethod
    def from_text(text: str) -> bytes:
        try:
            return base64.b64decode(
                text + "=" * (-len(text) % 4), altchars=b"-_", validate=True
            )
        except binascii.Error:
            raise ValueError("not base64url") from None

    @staticmethod
    def bound_text(
        *, environment: str, account: str, request_id: str, provider: str
    ) -> bytes:
        """What the lock is bound to: a key for another request or environment stays shut."""
        return json.dumps(
            {
                "account": account,
                "environment": environment,
                "provider": provider,
                "request": request_id,
                "v": _LOCK_VERSION,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    @staticmethod
    def code_for(request_id: str, public_key: bytes) -> str:
        """The code that belongs to this request and to this public key.

        It is no secret by itself. If somebody swapped the public key on the way,
        the code onex shows and the one worked out here differ.

        Only the exact form of an id has a code. A browser drops a tail after "#",
        so with a free tail somebody on onex's connection could search until the
        code for onex's own key equals the code for a swapped one.
        """
        try:
            exact = str(UUID(request_id)) == request_id
        except ValueError:
            exact = False
        if not exact:
            raise ValueError("not the exact form of a request id")
        parts = (_CODE_VERSION, request_id.encode("ascii"), public_key)
        number = int.from_bytes(hashlib.sha256(b"\0".join(parts)).digest(), "big")
        code = ""
        for sign in _CODE_FORM:
            if sign == "?":
                number, place = divmod(number, len(_LETTERS))
                sign = _LETTERS[place]
            code += sign
        return code

    def usable(self, public_key: bytes) -> bool:
        """False for the few public keys that would give everybody the same lock."""
        try:
            self._lock("made-up", public_key, b"")
        except ValueError:
            return False
        return True

    def prove(self) -> None:
        """Lock and open a made-up value, or raise. Run by the image build and at the start."""
        private = X25519PrivateKey.generate()
        locked = self._lock(
            "made-up", private.public_key().public_bytes_raw(), b"proof"
        )
        if _SUITE.decrypt(self.from_text(locked), private, b"proof") != b"made-up":
            raise RuntimeError("the encryption library does not open what it locked")
