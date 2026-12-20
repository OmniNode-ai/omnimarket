# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind acceptance evidence to the ticket and its product change before closing."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import ValidationError

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.models.model_dod_verify_state import ModelDodVerifyState
from omnimarket.models.ticket_closer import (
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)
from omnimarket.nodes.node_dod_verify.services.durable_evidence_gate import (
    default_contract_path,
)


def verified_contract_refusal(
    state: ModelDodVerifyState, *, publish_required: bool
) -> str:
    """A product-contract pass must identify one ticket and a full Git object."""
    if (
        (state.dry_run and publish_required)
        or state.failed_count
        or state.error_message
    ):
        return "verifier reported a dry run, failure or error"
    if state.criteria_drift:
        return "acceptance criteria drifted during verification"
    if state.contract_source is not EnumDodContractSource.PRODUCT_REPOSITORY:
        return "verifier did not bind a product repository"
    try:
        subject = ModelDodContractSubject(
            source=state.contract_source,
            repository=state.contract_repository,
            commit_sha=state.contract_commit_sha,
            repo_path=state.contract_repo_path,
        )
    except ValidationError:
        return "verifier did not identify a complete repository and revision"
    if not (
        subject.repository or ""
    ).strip() or subject.repo_path != default_contract_path(state.ticket_id):
        return "verifier did not bind the ticket's repository contract"
    return ""


def subject_refusal(
    candidate: ModelCloserCandidate,
    reading: ModelCloserVerifyReading,
    repositories: Mapping[str, str],
) -> str:
    """Check the acceptance verdict's own subject before considering runtime receipts."""
    if reading.error_code or reading.failed_count:
        return reading.error_code or "verifier reported failed checks"
    proof = candidate.runtime_proof
    if proof is None or not proof.repo_path or not proof.change_sha:
        return "no repository and revision for the merged change"
    expected = repositories.get(proof.repo_path)
    if not expected or expected.casefold() != reading.contract_repository.casefold():
        return "verifier repository does not match the merged change"
    # Hosted verification can delegate the live comparison to the Done gate.
    # When the verifier did read the ticket its revision must match discovery.
    if (
        reading.criteria_revision
        and reading.criteria_revision != candidate.criteria_revision
    ):
        return "acceptance criteria changed since the candidate was read"
    if not reading.head_revision:
        return "no verified contract revision"
    if (
        reading.head_revision != proof.change_sha
        and GitRevisionContainment(proof.repo_path).contains(
            change_sha=proof.change_sha, revision=reading.head_revision
        )
        is not True
    ):
        return "verified contract revision does not contain the merged change"
    return ""
