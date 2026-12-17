# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports and settings the record-summary policy handler resolves from its container (OMN-27664)."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict


class ModelStoredPolicyRow(BaseModel):
    """One stored revision, as the store holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: int
    behavior_hash: str
    document_json: str
    written_by: str


class ProtocolRecordSummaryPolicyStore(Protocol):
    """The I/O boundary: the newest revision, and an insert-only write keyed on revision."""

    def latest(self) -> ModelStoredPolicyRow | None: ...

    def insert(self, row: ModelStoredPolicyRow) -> bool:
        """Insert one revision; False (and no row changed) when that revision exists."""
        ...


class ProtocolBackendClassifier(Protocol):
    def destination_class(self, backend_id: str) -> str: ...


class ProtocolClassVerdicts(Protocol):
    def verdict_for(self, summary_class: str) -> str: ...


class ProtocolSummaryClient(Protocol):
    def summarize(
        self,
        *,
        backend_id: str,
        strategy: str,
        prompt_sha256: str,
        record_text: str,
        timeout_seconds: int,
    ) -> str: ...


class ModelRecordSummaryPolicySettings(BaseModel):
    """The injected settings: the three principals and the reader's environment.

    An unset principal authorizes nobody and an unset environment reads every
    document as ``wrong_environment``: both fail closed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operator_principal: str | None = None
    promotion_principal: str | None = None
    safety_principal: str | None = None
    reader_environment: str | None = None
