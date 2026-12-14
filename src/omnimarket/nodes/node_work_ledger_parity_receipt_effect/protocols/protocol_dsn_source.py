# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the projection login comes from: the settings store's document and the secret store, both as dependencies."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.inference.secret_store_resolver import resolve_api_key
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.models.model_parity_receipt import (
    ModelParityReceiptDsnDocument,
    ModelParityReceiptSettings,
)


class ProtocolDsnSource(Protocol):
    def document(self, settings: ModelParityReceiptSettings) -> Mapping[str, str]:
        """The login settings the store holds; raise when the store holds no record of them."""

    def fetch_secret(self, reference: str) -> str:
        """The secret the reference names, fetched now; raise when it resolves to nothing."""


class StoreDsnSource:
    """The declared settings store through the shared loader (no file is opened) and the secret store by reference."""

    def document(self, settings: ModelParityReceiptSettings) -> Mapping[str, str]:
        return load_structured_overlay(
            settings.dsn_overlay_id,
            ModelParityReceiptDsnDocument,
            files=False,
            missing_message=f"settings store record {settings.dsn_overlay_id} is absent",
        ).model_dump()

    def fetch_secret(self, reference: str) -> str:
        secret = resolve_api_key(reference)
        if secret is None:
            raise KeyError(f"secret reference {reference} resolved to nothing")
        return secret.get_secret_value()


class InMemoryDsnSource:
    """A fixed document and a fixed secret table; records the references it was asked for."""

    def __init__(
        self,
        document: Mapping[str, str] | None = None,
        secrets: Mapping[str, str] | None = None,
    ) -> None:
        self._document = dict(document or {})
        self._secrets = dict(secrets or {})
        self.fetched: list[str] = []

    def document(self, settings: ModelParityReceiptSettings) -> Mapping[str, str]:
        return self._document

    def fetch_secret(self, reference: str) -> str:
        self.fetched.append(reference)
        return self._secrets[reference]


FetchSecret = Callable[[str], str]
