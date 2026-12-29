# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check-only contract prerequisites shared by the verifier and PR authoring."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_mapping_no_duplicates

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.declared_external_tools import (
    hosted_item_absent_tool,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
        ProtocolDodTicketCriteriaReader,
    )

# Repositories whose pull requests are known to run the hosted gate; they open
# the precondition with no caller-file read. Any other repository opens it only
# when its base branch carries ``CALLER_WORKFLOW_PATH``.
M4_REPOSITORIES = frozenset(
    {"omnibase_core", "omnibase_infra", "omnimarket", "omniclaude", "omnidash"}
)

# Executables the running verifier provides that a PR writer may not, so
# authoring judges these names as commands. ``onex`` is a shell alias on the
# operator Mac and on no lab host's PATH, while the verifier resolves it itself
# (OMN-27806). docker is not one of them (OMN-25856).
VERIFIER_HOST_TOOLS = frozenset({"onex"})
# Programs the running verifier that judges a Done write does not have. A hosted
# check this change writes that starts with one is refused at authoring and by
# the local Done gate.
VERIFIER_ABSENT_TOOLS = frozenset({"docker"})


def cited_tickets(text: str) -> tuple[str, ...]:
    """The receipt-gate title rule: sorted, distinct, case-sensitive OMN ids."""
    return tuple(sorted(set(re.findall(r"OMN-[0-9]+", text))))


def missing_contract_message(ticket: str) -> str:
    """The receipt-gate refusal, also used before a push or a PR exists."""
    return f"pull request cites {ticket} but carries no contracts/{ticket}.yaml"


def contract_structure_failure(
    ticket_id: str, raw: dict[str, Any], path: Path | None
) -> ModelEvidenceCheckResult | None:
    """The collector's existing ticket/evidence checks, without executing checks."""
    contract_ticket_id = raw.get("ticket_id")
    if contract_ticket_id != ticket_id:
        return ModelEvidenceCheckResult(
            evidence_id="contract",
            description=f"Contract ticket mismatch: {path}",
            status=EnumEvidenceCheckStatus.FAILED,
            message=(
                f"Expected ticket_id {ticket_id!r}, found {contract_ticket_id!r}."
            ),
        )
    dod_items = raw.get("dod_evidence", [])
    if not isinstance(dod_items, list):
        return ModelEvidenceCheckResult(
            evidence_id="contract",
            description=f"Invalid dod_evidence structure in contract: {path}",
            status=EnumEvidenceCheckStatus.FAILED,
            message="dod_evidence must be a list of mappings.",
        )
    if not dod_items:
        return ModelEvidenceCheckResult(
            evidence_id="contract",
            description=f"No dod_evidence entries in contract: {path}",
            status=EnumEvidenceCheckStatus.SKIPPED,
            message="Contract has empty or missing dod_evidence[] section.",
        )
    return None


PARENT_TICKETS_FIELD = "parent_tickets"
CALLER_WORKFLOW_PATH = ".github/workflows/call-repo-evidence-gate.yml"


def parse_parent_tickets(value: str) -> tuple[str, ...]:
    """The overlay's ``parent_tickets`` value: OMN ids separated by commas or spaces."""
    return tuple(sorted(set(re.findall(r"OMN-[0-9]+", value))))


def contract_prerequisite(
    ticket: str,
    text: str | None,
    *,
    base_text: str | None = None,
    parent_tickets: Sequence[str] | None = None,
    cited: Sequence[str] = (),
    refuse_carried: bool = True,
    ticket_reader: ProtocolDodTicketCriteriaReader | None = None,
) -> str | None:
    """Presence and static verifier prerequisites; never run declared commands.

    ``base_text`` is the same ticket's contract at the base branch (``None`` when
    the base has none, or the caller did not read it: then every item counts as the
    pull request's own). ``refuse_carried`` is False where the hosted gate exempts a
    pin-only or release pull request that adds no evidence, which only its diff
    shows. ``parent_tickets`` is the declared umbrella list (``None``
    when unreadable, which refuses nothing) and ``cited`` every ticket the pull
    request cites. A change that only withdraws claims (OMN-28192) is judged against
    the live ticket, read by ``ticket_reader`` or else over the bus; unread refuses.
    """
    from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
        withdrawal_only_contract,
    )
    from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
        derive_falsifier_items,
    )
    from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
        _invalid_check_value_reason,
    )

    if text is None:
        return missing_contract_message(ticket)
    path = Path("contracts") / f"{ticket}.yaml"
    try:
        raw = cast(
            "dict[str, Any]", load_yaml_mapping_no_duplicates(text, source=str(path))
        )
    except (yaml.YAMLError, ValueError) as exc:
        return f"{path}: {exc}"
    failure = contract_structure_failure(ticket, raw, path)
    if failure is not None:
        return f"{path}: {failure.message}"
    items: list[Any] = raw["dod_evidence"]  # contract_structure_failure checked it.
    for item in items:
        if not isinstance(item, dict):
            return f"{path}: dod_evidence must be a list of mappings."
        checks = item.get("checks")
        if not isinstance(checks, list) or not checks:
            return f"{path}: evidence checks must be a non-empty list."
        for check in checks:
            if not isinstance(check, dict):
                return f"{path}: evidence checks must be mappings."
            if check.get("check_type") in {"command", "test_passes"}:
                value = check.get("command") or check.get("check_value") or ""
                if not isinstance(value, str):
                    return f"{path}: check value must be a string."
                reason = _invalid_check_value_reason(
                    # An absent tool is still a command word: who may run
                    # it is judged below, for this change's own items only.
                    value,
                    verifier_host_tools=VERIFIER_HOST_TOOLS | VERIFIER_ABSENT_TOOLS,
                )
                if reason:
                    return f"{path}: INVALID_CHECK_VALUE_NOT_A_COMMAND: {reason}"
    # Reuse the verifier's binding/retirement logic. Authorship must declare
    # evidence per AC; preflight does not mint or execute derived falsifiers.
    _, summary = derive_falsifier_items(
        raw,
        items,
        repo_candidates=(),
        path_exists=lambda _repo, _selector: False,
        declared_runner=lambda _repo, _selector: None,
    )
    if summary.unbound_criteria:
        return f"{path}: unbound acceptance criteria: {', '.join(summary.unbound_criteria)}"
    own = _own_evidence(raw, base_text, path)
    if not own and refuse_carried:
        return (
            f"{path}: every evidence item and acceptance criterion in {path} is "
            "carried unchanged from the merge base's contract; this pull request "
            "binds no evidence of its own"
        )
    for item in own:
        tool = hosted_item_absent_tool(item, VERIFIER_ABSENT_TOOLS)
        if tool:
            return (
                f"{path}: VERIFIER_TOOL_NOT_AVAILABLE: evidence item "
                f"{item.get('id')} starts with '{tool}', which the running verifier "
                "does not have; use a command it has, or scope the item "
                "local_done_gate and bind no criterion to it"
            )
    if (
        own
        and not any(item.get("binds_ac") for item in own)
        and not withdrawal_only_contract(
            text, base_text, lambda: live_ticket_text(ticket, text, ticket_reader)
        )
    ):
        ids = ", ".join(str(item.get("id")) for item in own)
        return (
            f"{path}: zero bound checks: the evidence this pull request adds or "
            f"changes ({ids}) binds no acceptance criterion, and the hosted gate "
            "refuses it. Name the criterion the change proves in the item's binds_ac; "
            "when the ticket lists none, or the change proves only part of one, append "
            "the criterion the change does prove first with onex ticket "
            f"append-criteria {ticket}"
        )
    if (
        parent_tickets is not None
        and ticket in parent_tickets
        and set(cited) <= {ticket}
    ):
        return (
            f"{path}: {ticket} is a parent ticket and the only ticket cited; "
            "cite the child ticket that carries the evidence"
        )
    return None


def live_ticket_text(
    ticket: str, text: str, ticket_reader: ProtocolDodTicketCriteriaReader | None = None
) -> str | None:
    """The live ticket body for a contract that retires a binding; ``None`` when unread.

    A contract with no ``supersedes_ac_binding`` entry asks for no read.
    """
    if "supersedes_ac_binding" not in text:
        return None
    from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
        contract_ticket_reader,
    )

    declared = Path(__file__).parents[1] / "contract.yaml"
    return (ticket_reader or contract_ticket_reader(declared)).read(ticket).description


def needs_base_contract(text: str) -> bool:
    """Whether the refusal depends on which evidence items this change wrote.

    True for an unbound item, and for a hosted item that starts with a tool the
    running verifier does not have: a carried one is not refused. A contract that
    does not parse needs none; ``contract_prerequisite`` refuses it.
    """
    try:
        raw = load_yaml_mapping_no_duplicates(text, source="contract")
    except (yaml.YAMLError, ValueError):
        return False
    items = raw.get("dod_evidence")
    return isinstance(items, list) and any(
        isinstance(item, dict)
        and (
            not item.get("binds_ac")
            or hosted_item_absent_tool(item, VERIFIER_ABSENT_TOOLS)
        )
        for item in items
    )


def _own_evidence(
    raw: dict[str, Any], base_text: str | None, path: Path
) -> list[dict[str, Any]]:
    """The head's evidence items that are new or changed against the base contract."""
    from omnimarket.nodes.node_dod_verify.services.occ_replay import (
        carried_evidence_ids,
    )

    carried: set[str] = set()
    if base_text is not None:
        try:
            base_raw = load_yaml_mapping_no_duplicates(base_text, source=str(path))
        except (yaml.YAMLError, ValueError):
            pass  # a base that does not parse carries nothing over.
        else:
            carried = set(carried_evidence_ids(raw, base_raw))
    return [item for item in raw["dod_evidence"] if item.get("id") not in carried]
