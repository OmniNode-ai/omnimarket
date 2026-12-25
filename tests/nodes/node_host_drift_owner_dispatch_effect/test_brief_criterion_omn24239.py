# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The brief of a drift lane tells it which criterion its fix proves, so the hand-off accepts a drift-cause fix (OMN-24239 AC36).

A drift lane's brief and CLAIM named no requirement: one pull request was refused because the contract's ``delivers`` list
still held the criterion of an earlier change, another because a cause fix that delivers no criterion meets no
integration-proof item. The assertions read the brief the handler hands the preparer, which is what the lane reads.
"""

from __future__ import annotations

import pytest
import yaml

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOwnerRequest,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.handler_integration_proof import (
    check_integration_proof,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_integration_proof_request import (
    ModelIntegrationProofRequest,
)

from .support import item, overlay, rig

pytestmark = pytest.mark.unit


def _brief(host: str = "h-example") -> tuple[str, str, str, str]:
    """The brief of one dispatched cause, with its cause key, lane and ticket."""
    r = rig((item(host=host),))
    (lane,) = r.handler.handle(ModelDriftOwnerRequest(dry_run=False)).lanes
    text = r.briefs.briefs[lane.brief_path.removeprefix("memory://")]
    return text, lane.cause_key, lane.lane, overlay().dispatch.ticket


def test_brief_criterion_is_looked_up_by_cause_key_and_appended_when_absent() -> None:
    text, cause, lane, ticket = _brief()
    assert f"criterion of {ticket} that names the cause key {cause}" in text
    assert (
        f"onex ticket append-criteria {ticket} --label AC<n> "
        f"--line-file <file> --lane {lane}"
    ) in text
    assert "next free AC number" in text
    assert "the observed item" in text
    assert "a falsifier that is a test command" in text
    assert "Never rewrite another criterion" in text


def test_brief_criterion_is_named_before_the_first_code_change() -> None:
    text = _brief()[0]
    assert "Before your first code change" in text
    assert text.index("Before your first code change") < text.index(
        "Find why the item drifted"
    )


def test_brief_criterion_is_claimed_delivered_and_bound_to_an_integration_proof() -> (
    None
):
    text, _, _, ticket = _brief()
    assert "proves: AC<n>" in text
    assert f"contracts/{ticket}.yaml" in text
    assert "`delivers:` to exactly [AC<n>]" in text
    assert "`test_passes` item with binds_ac: [AC<n>]" in text
    assert "`integration-proof` and names AC<n>" in text
    assert "execution_scope: local_done_gate and no binds_ac" in text
    assert "drift check clearing the item" in text
    assert "needs a lab rollout, say so and wait" in text


def test_brief_criterion_takes_the_host_from_the_item_only() -> None:
    other = _brief("h-other")[0]
    assert "h-other" in other
    assert "h-example" not in other


def _contract(*, bind_the_proof: bool) -> str:
    """A contract in the shape the brief asks for; ``bind_the_proof`` puts binds_ac on the proof item too."""
    proof: dict[str, object] = {
        "id": "dod-example-ac1-integration-proof",
        "execution_scope": "local_done_gate",
        "checks": [{"check_type": "command", "check_value": "onex run-node example"}],
    }
    if bind_the_proof:
        proof["binds_ac"] = ["AC1"]
    bound = {
        "id": "dod-example-ac1",
        "binds_ac": ["AC1"],
        "checks": [{"check_type": "test_passes", "check_value": "pytest example"}],
    }
    return yaml.safe_dump(
        {
            "delivers": ["AC1"],
            "requirements": [{"acceptance": [{"id": "AC1"}]}],
            "dod_evidence": [bound, proof],
        }
    )


def _violations(text: str) -> tuple[str, ...]:
    request = ModelBindsCheckRequest(head_text=text, base_text=None)
    return HandlerDodEvidenceBindsCheck().handle(request).violations


def test_brief_criterion_contract_shape_passes_the_binding_and_integration_checks() -> (
    None
):
    text = _contract(bind_the_proof=False)
    proof = check_integration_proof(
        ModelIntegrationProofRequest(
            ticket_id="OMN-1",
            contract_text=text,
            changed_paths=("src/example.py",),
        )
    )
    assert _violations(text) == ()
    assert proof.failure is None
    assert proof.proof_item_ids == ("dod-example-ac1-integration-proof",)


def test_brief_criterion_control_a_bound_integration_proof_item_is_refused() -> None:
    (violation,) = _violations(_contract(bind_the_proof=True))
    assert "may not carry binds_ac" in violation
