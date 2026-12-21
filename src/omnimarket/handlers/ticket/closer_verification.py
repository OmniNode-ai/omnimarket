# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind acceptance evidence to the ticket and its product change before closing."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from pydantic import ValidationError

from omnimarket.enums.enum_check_proof_class import EnumCheckProofClass
from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
)
from omnimarket.models.ticket_closer import (
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    merged_from_watcher,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)
from omnimarket.nodes.node_dod_verify.services.durable_evidence_gate import (
    default_contract_path,
)


def _complete_tally(state: ModelDodVerifyState) -> bool:
    """Recount the verifier's executable rows before trusting a pass on either path."""
    rows = [row for row in state.checks if not row.is_disposition]
    counts = Counter(row.status for row in rows)
    proofs = Counter(
        row.proof_class
        for row in rows
        if row.status is EnumEvidenceCheckStatus.VERIFIED
    )
    superseded = counts[EnumEvidenceCheckStatus.SUPERSEDED]
    excluded_skips = sum(row.unbindable_derived_overlay for row in rows)
    # A superseded check and an unbindable auto-derived overlay have no
    # verdict. Every other skipped or missing check must hold the ticket.
    return (
        not state.budget_checks_not_run
        and state.budget_checks_run in (None, len(rows))
        and state.superseded_count == superseded
        and state.skipped_count == state.unbindable_overlay_count == excluded_skips
        and state.total_checks == len(rows) - superseded - excluded_skips
        and state.total_checks == state.verified_count + state.non_probative_count
        and state.verified_count == counts[EnumEvidenceCheckStatus.VERIFIED]
        and state.non_probative_count == counts[EnumEvidenceCheckStatus.NON_PROBATIVE]
        and state.behavior_proving_count == proofs[EnumCheckProofClass.BEHAVIOR] > 0
        and state.readback_proving_count == proofs[EnumCheckProofClass.READBACK]
        and not any(row.is_disposition and row.binds_ac for row in state.checks)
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
    if not _complete_tally(state):
        return "verifier did not supply a complete, consistent set of execution results"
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
    # Hosted verification can delegate the live comparison to the Done gate.
    # When the verifier did read the ticket its revision must match discovery.
    if (
        reading.criteria_revision
        and reading.criteria_revision != candidate.criteria_revision
    ):
        return "acceptance criteria changed since the candidate was read"
    proof = candidate.runtime_proof
    return merged_subject_refusal(
        (proof.repo_path, proof.change_sha) if proof else None,
        repositories,
        contract_repository=reading.contract_repository,
        head_revision=reading.head_revision,
    )


def merged_subject_refusal(
    merge: tuple[str, str] | None,
    repositories: Mapping[str, str],
    *,
    contract_repository: str | None,
    head_revision: str | None,
) -> str:
    """Bind the verifier to the ticket's independently located default-branch merge."""
    if not merge or not merge[0] or not merge[1]:
        return "no repository and revision for the merged change"
    repo_path, change_sha = merge
    expected = repositories.get(repo_path)
    if not expected or expected.casefold() != (contract_repository or "").casefold():
        return "verifier repository does not match the merged change"
    if not head_revision:
        return "no verified contract revision"
    if (
        head_revision != change_sha
        and GitRevisionContainment(repo_path).contains(
            change_sha=change_sha, revision=head_revision
        )
        is not True
    ):
        return "verified contract revision does not contain the merged change"
    return ""


def watcher_conflicts(
    ticket_id: str, state: Mapping[str, object] | None, history: Mapping[str, str]
) -> bool:
    """A fresh watcher can contradict a stale local history, never substitute for it."""
    if state is None:
        return False
    if not set(merged_from_watcher(state).get(ticket_id, ())).issubset(history):
        return True
    merges = state.get("merges", {})
    if not isinstance(merges, Mapping):
        return True
    # Retained merge rows outlive PR facts. Match title and branch with the same
    # ticket rules, then require each PR's exact merge object in the clone.
    records = {
        key: {"facts": {**row, "state": "MERGED"}}
        for key, row in merges.items()
        if isinstance(row, Mapping)
    }
    for key in merged_from_watcher({"prs": records}).get(ticket_id, ()):
        if key not in history or key not in records:
            return True
        if records[key]["facts"].get("merge_sha") != history[key]:
            return True
    return False
