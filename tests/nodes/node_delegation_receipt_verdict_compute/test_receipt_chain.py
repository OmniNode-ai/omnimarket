# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Signed, chained delegation receipts: edit, deletion and export checks."""

from __future__ import annotations

import base64
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import SecretStr

from omnimarket.models.agent_message.model_agent_signing_key import (
    ModelAgentSigningKey,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.handlers.handler_receipt_chain import (
    export_chain,
    public_key_b64,
    sign_receipt,
    verify_chain,
    verify_export,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_receipt_verdict_request import (
    ModelDelegationReceipt,
)

pytestmark = pytest.mark.unit
RUN = UUID("b147a61f-7bf1-49c7-9cf1-655207982d61")
CORR = UUID("697a54f5-33fd-44f7-98ef-d05ec4e7a91e")


def _key() -> ModelAgentSigningKey:
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    return ModelAgentSigningKey(
        key_id="runtime-key-1", seed=SecretStr(base64.b64encode(seed).decode())
    )


def _receipt(n: int) -> ModelDelegationReceipt:
    return ModelDelegationReceipt.model_validate(
        {
            "topic": "onex.evt.omnimarket.delegate-skill-completed.v1",
            "envelope": ModelEventEnvelope(
                payload={"n": n}, correlation_id=CORR
            ).model_dump(mode="json"),
        }
    )


def _chain(key: ModelAgentSigningKey, count: int = 3):
    links = []
    for n in range(count):
        links.append(
            sign_receipt(
                _receipt(n),
                runtime_id="runtime-a",
                parent_run_id=RUN,
                previous=links[-1] if links else None,
                key=key,
            )
        )
    return links


def test_receipt_signed_chained() -> None:
    key = _key()
    links = _chain(key)
    assert all(link.signature and link.runtime_id == "runtime-a" for link in links)
    assert all(link.parent_run_id == RUN for link in links)
    assert links[1].previous_hash == links[0].receipt_hash
    assert links[2].previous_hash == links[1].receipt_hash
    assert verify_chain(links, public_key_b64(key)).valid


def test_edited_receipt_fails_chain() -> None:
    key = _key()
    links = _chain(key)
    links[1] = links[1].model_copy(update={"receipt": _receipt(99)})
    verdict = verify_chain(links, public_key_b64(key))
    assert not verdict.valid
    assert verdict.broken_at == 1


def test_deleted_receipt_fails_chain() -> None:
    key = _key()
    links = _chain(key)
    verdict = verify_chain([links[0], links[2]], public_key_b64(key))
    assert not verdict.valid
    assert verdict.broken_at == 1


def test_resigned_by_another_key_fails_chain() -> None:
    links = _chain(_key())
    assert not verify_chain(links, public_key_b64(_key())).valid


def test_exported_chain_verifies() -> None:
    key = _key()
    links = _chain(key)
    exported = export_chain(links, public_key_b64(key))
    assert verify_export(exported).valid
    assert verify_export(exported, trusted_public_key=public_key_b64(key)).valid
    assert not verify_export(exported, trusted_public_key=public_key_b64(_key())).valid
    tampered = exported.replace('"n":1', '"n":7')
    assert tampered != exported
    assert not verify_export(tampered).valid
