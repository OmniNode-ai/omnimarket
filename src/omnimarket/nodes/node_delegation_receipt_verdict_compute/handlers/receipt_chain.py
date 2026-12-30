# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Sign, chain, verify and export delegation receipts.

Each link's hash covers the receipt, the signing runtime, the parent run, its position and the previous
link's hash; the signature covers that hash. An edit changes a hash, a deletion breaks the next link's
previous hash or position, and an export carries its own public key so it verifies without the runtime.
The signing key arrives as a settings-store reference resolved by the caller, never a value in a file.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Sequence
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import ValidationError

from omnimarket.models.agent_message.model_agent_signing_key import (
    ModelAgentSigningKey,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_receipt_verdict_request import (
    ModelDelegationReceipt,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_signed_receipt import (
    GENESIS_PREVIOUS_HASH,
    ModelChainVerdict,
    ModelReceiptChainExport,
    ModelSignedDelegationReceipt,
)


def _link_hash(
    receipt: ModelDelegationReceipt,
    runtime_id: str,
    parent_run_id: UUID,
    sequence: int,
    previous_hash: str,
) -> str:
    body = {
        "receipt": receipt.model_dump(mode="json"),
        "runtime_id": runtime_id,
        "parent_run_id": str(parent_run_id),
        "sequence": sequence,
        "previous_hash": previous_hash,
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def public_key_b64(key: ModelAgentSigningKey) -> str:
    """The base64 public key that checks signatures made with key."""
    seed = base64.b64decode(key.seed.get_secret_value(), validate=True)
    raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    return base64.b64encode(raw).decode()


def sign_receipt(
    receipt: ModelDelegationReceipt,
    *,
    runtime_id: str,
    parent_run_id: UUID,
    previous: ModelSignedDelegationReceipt | None,
    key: ModelAgentSigningKey,
) -> ModelSignedDelegationReceipt:
    """Write the next link after previous (None starts a chain)."""
    previous_hash = GENESIS_PREVIOUS_HASH if previous is None else previous.receipt_hash
    sequence = 0 if previous is None else previous.sequence + 1
    receipt_hash = _link_hash(
        receipt, runtime_id, parent_run_id, sequence, previous_hash
    )
    seed = base64.b64decode(key.seed.get_secret_value(), validate=True)
    signature = Ed25519PrivateKey.from_private_bytes(seed).sign(receipt_hash.encode())
    return ModelSignedDelegationReceipt(
        receipt=receipt,
        runtime_id=runtime_id,
        parent_run_id=parent_run_id,
        sequence=sequence,
        previous_hash=previous_hash,
        receipt_hash=receipt_hash,
        key_id=key.key_id,
        signature=base64.b64encode(signature).decode(),
    )


def verify_chain(
    links: Sequence[ModelSignedDelegationReceipt], public_key: str
) -> ModelChainVerdict:
    """Check every hash, signature, position and previous-hash link from the first receipt."""
    try:
        verifier = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key, validate=True)
        )
    except (binascii.Error, ValueError):
        return ModelChainVerdict(valid=False, reason="bad-public-key")
    expected_previous = GENESIS_PREVIOUS_HASH
    for index, link in enumerate(links):
        if link.sequence != index:
            return ModelChainVerdict(
                valid=False, reason="missing-receipt", broken_at=index
            )
        if link.previous_hash != expected_previous:
            return ModelChainVerdict(valid=False, reason="broken-link", broken_at=index)
        recomputed = _link_hash(
            link.receipt,
            link.runtime_id,
            link.parent_run_id,
            link.sequence,
            link.previous_hash,
        )
        if recomputed != link.receipt_hash:
            return ModelChainVerdict(
                valid=False, reason="edited-receipt", broken_at=index
            )
        try:
            verifier.verify(
                base64.b64decode(link.signature, validate=True), recomputed.encode()
            )
        except (InvalidSignature, binascii.Error, ValueError):
            return ModelChainVerdict(
                valid=False, reason="bad-signature", broken_at=index
            )
        expected_previous = link.receipt_hash
    return ModelChainVerdict(valid=True, reason="ok")


def export_chain(links: Sequence[ModelSignedDelegationReceipt], public_key: str) -> str:
    """The tenant's chain as JSON, carrying the public key that checks it."""
    return ModelReceiptChainExport(
        public_key=public_key, links=tuple(links)
    ).model_dump_json()


def verify_export(
    exported: str, trusted_public_key: str | None = None
) -> ModelChainVerdict:
    """Verify an export from its own text; pin trusted_public_key to refuse a re-signed chain."""
    try:
        parsed = ModelReceiptChainExport.model_validate_json(exported)
    except ValidationError:
        return ModelChainVerdict(valid=False, reason="malformed-export")
    if trusted_public_key is not None and parsed.public_key != trusted_public_key:
        return ModelChainVerdict(valid=False, reason="untrusted-key")
    return verify_chain(parsed.links, parsed.public_key)


__all__: list[str] = [
    "export_chain",
    "public_key_b64",
    "sign_receipt",
    "verify_chain",
    "verify_export",
]
