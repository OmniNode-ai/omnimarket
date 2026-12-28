# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the same contract and gate facts at the landing effect boundary."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from omnimarket.enums.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)
from omnimarket.events.pr_arm_gate import EnumArmActionMode
from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    PrLandingGateFactsConfig,
    PrLandingOrchestratorConfig,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts import (
    decide_gate,
    marker_holds,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.ports import (
    ProtocolPrLandingGateFacts,
)

GateFactsFactory = Callable[[PrLandingGateFactsConfig], ProtocolPrLandingGateFacts]


def _authorized(
    config: PrLandingOrchestratorConfig,
    repository: str,
    operation: EnumPrLandingGithubOperation,
    base_ref: str,
) -> bool:
    """A pending command cannot grant authority withdrawn by the current lane."""
    if operation not in (
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
        EnumPrLandingGithubOperation.ENQUEUE,
    ):
        return False
    mode = config.mutation_mode(repository, operation)
    policy = config.arm_policy
    return (
        mode is EnumPrLandingGithubMode.ENFORCE
        and base_ref in config.served_base_refs
        and policy.action_mode is EnumArmActionMode.ENFORCE
        and not policy.kill_switch
        and policy.wave_cap > 0
    )


async def mutation_refusal(
    repository: str,
    pr_number: int,
    head_sha: str,
    *,
    base_ref: str,
    operation: EnumPrLandingGithubOperation,
    clock: Callable[[], float],
    reader_factory: GateFactsFactory,
    command_pending: Callable[[], Awaitable[bool]],
    title: str = "",
    labels: tuple[str, ...] = (),
) -> tuple[str | None, tuple[str, ...]]:
    """The refusal code (None allows the write) and the holds read.

    Only the code leaves on a refusal; private projection details stay local.
    A HOLD row or a hold word is returned to be recorded and never refuses
    (OMN-28628).
    """
    unknown = EnumPrLandingWithheldReason.LEDGER_HOLDS_UNKNOWN.value
    try:
        config = load_contract_config()
        if config.requires_grant(repository, base_ref):
            return EnumPrLandingWithheldReason.GRANT_REQUIRED.value, ()
        if not _authorized(config, repository, operation, base_ref):
            return EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED.value, ()
        gate = config.gate_facts
        if gate is None:
            return unknown, ()
        reader = reader_factory(gate)
        started = datetime.fromtimestamp(clock(), UTC)
        read = (repository, pr_number, head_sha, started)
        facts = await reader.read(*read)
        now = datetime.fromtimestamp(clock(), UTC)
        if now < started or now - started > gate.ledger_freshness_bound:
            return unknown, ()
        if not facts.matches_read(*read):
            return unknown, ()
        # A projection can advance between queries. Only this post-read clock
        # bounds it from above, never the workflow event or the read start.
        newest = facts.ledger_newest_projected_at
        if newest is not None and newest > now:
            return unknown, ()
        decision = decide_gate(
            facts,
            now=now,
            lab_proof_required=gate.requires_lab_proof(repository),
            ledger_freshness_bound=gate.ledger_freshness_bound,
        )
    except Exception:
        # A failed projection or invalid configuration cannot authorize a write.
        return unknown, ()
    if decision.withheld is not None:
        return decision.withheld.value, ()

    # Recheck the dispatched identity after reading the projections. An old
    # delivery can outlive a terminal refusal, even at the same PR and head.
    denied = EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED.value
    try:
        if not await command_pending():
            return denied, ()
        current = load_contract_config()
        if not _authorized(current, repository, operation, base_ref):
            return denied, ()
        finished = datetime.fromtimestamp(clock(), UTC)
    except Exception:
        # Neither database diagnostics nor a missing row authorize a write.
        return denied, ()
    if (
        current.gate_facts != gate
        or finished < now
        or finished - started > gate.ledger_freshness_bound
    ):
        return unknown, ()
    if newest is None or finished - newest > gate.ledger_freshness_bound:
        return unknown, ()
    rows = tuple(f"hold_row:{hold_id}" for hold_id in decision.hold_ids)
    return None, (*rows, *marker_holds(title, labels))
