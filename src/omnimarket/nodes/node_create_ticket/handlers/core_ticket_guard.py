# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The ticket-creation gate as the omnibase_core validator, run in process (OMN-22850).

``node_create_ticket`` used to run the installed omniclaude guard script as a subprocess.
This guard calls ``omnibase_core.validation.checker_ticket_creation`` directly with the
rule rows of the core contract, so the gate no longer depends on a plugin being installed
on the host. The refusal keeps the guard's shape: one ``* [<code>] <field>: <reason>`` line
per finding, in order, so ``guard_finding_codes`` reads the codes back from the reason.

The guard adds one finding of its own (OMN-27922): a lane create that carries a
``Diagnosis:`` line also carries a ``Fix-site:`` line, or the queue line written for the
ticket later names no file and is dropped. A draft create is not asked: its description
carries only the lane stamp, so no such line can be added to it.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml
from omnibase_core.models.contracts.subcontracts.model_validator_subcontract import (
    ModelValidatorSubcontract,
)
from omnibase_core.validation import validator_base
from omnibase_core.validation.checker_rule_parameters import rule_string
from omnibase_core.validation.checker_ticket_creation import (
    check_ticket_creation,
    rows_of,
)
from omnibase_core.validation.validator_ticket_creation import ledger_line_lookup

from omnimarket.handlers.handler_lane_intake import ModelLaneIntakePolicy
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    ModelTicketGuardDecision,
)

__all__ = [
    "CORE_GUARD_ID",
    "CoreTicketGuard",
    "core_lane_intake_policy",
]

#: The ``guard_path`` a decision of this guard carries: the validator, not a file.
CORE_GUARD_ID = "omnibase_core.validation.checker_ticket_creation"

_CONTRACT_FILE = "ticket_creation.validation.yaml"
_FIX_SITE_LINE = re.compile(r"(?im)^[ \t]*Fix-site:[ \t]*\S")


@lru_cache(maxsize=1)
def _core_contract() -> ModelValidatorSubcontract:
    """The core validator's rule rows, read from the contract file beside the validator base."""
    path = Path(validator_base.__file__).parent / "contracts" / _CONTRACT_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    nested = data.get("validation") if isinstance(data, dict) else None
    return ModelValidatorSubcontract.model_validate(nested or data)


def core_lane_intake_policy() -> ModelLaneIntakePolicy:
    """The lane-intake label and stamp prefix, read from the core contract's ``lane_intake`` row."""
    contract = _core_contract()
    row = rows_of(contract)["lane_intake"]
    return ModelLaneIntakePolicy(
        label=rule_string(row, "label"), stamp_prefix=rule_string(row, "stamp_prefix")
    )


def _lacks_fix_site(
    tool_input: dict[str, object], contract: ModelValidatorSubcontract
) -> bool:
    """A create whose description has a ``Diagnosis:`` line and no ``Fix-site:`` line."""
    rows = rows_of(contract)
    fields = rows["payload_fields"]
    if rule_string(fields, "id_field") in tool_input:
        return False
    description = tool_input.get(rule_string(fields, "description_field"))
    if not isinstance(description, str) or _FIX_SITE_LINE.search(description):
        return False
    diagnosis_line = rule_string(rows["missing_diagnosis"], "line_pattern")
    return re.search(diagnosis_line, description) is not None


class CoreTicketGuard:
    """Judges a ``save_issue`` payload with the omnibase_core ticket-creation checker."""

    def __init__(
        self,
        lane: str | None = None,
        ledger_path: Path | None = None,
        *,
        draft: bool = False,
    ) -> None:
        self.lane = lane
        self.ledger_path = ledger_path
        self.draft = draft

    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        contract = _core_contract()
        result = check_ticket_creation(
            tool_input,
            contract,
            lane=self.lane,
            ledger_line_exists=ledger_line_lookup(self.ledger_path),
        )
        findings = [(f.code, f.field, f.reason, f.fix) for f in result.findings]
        if (
            self.lane is not None
            and not self.draft
            and _lacks_fix_site(tool_input, contract)
        ):
            findings.append(
                (
                    "fix_site_missing",
                    "description",
                    "the create carries a Diagnosis: line and no Fix-site: line",
                    "add a line of its own naming the file the fix changes: "
                    "`Fix-site: <repo>@<base>:<path>`",
                )
            )
        if not findings:
            return ModelTicketGuardDecision(admitted=True, guard_path=CORE_GUARD_ID)
        reason = "\n".join(
            f"  * [{code}] {field}: {why} ({fix})" for code, field, why, fix in findings
        )
        return ModelTicketGuardDecision(
            admitted=False,
            reason=reason,
            guard_path=CORE_GUARD_ID,
            finding_codes=[code for code, *_ in findings],
        )
