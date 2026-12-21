# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A landing replay cannot discharge the later dev observation."""

from pathlib import Path

import pytest
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract

from omnimarket.models.dod_closeout_sweep import (
    EnumTicketDecision,
    ModelAcceptanceState,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_ticket_rules import (
    box_ticks,
    decide_ticket,
)

pytestmark = pytest.mark.unit


def test_canary_replay_leaves_the_live_acceptance_box_open() -> None:
    path = Path(__file__).resolve().parents[3] / "contracts" / "OMN-20866.yaml"
    contract = ModelTicketContract.from_yaml(path.read_text(encoding="utf-8"))
    replay = next(
        item for item in contract.dod_evidence if item.id == "dod-omn20866-ac2"
    )
    check = {
        "evidence_id": replay.id,
        "binds_ac": list(replay.binds_ac),
        "status": "verified",
    }

    verdict = {"verify_status": "verified", "checks": [check]}
    _, ticks, unmet = box_ticks(
        "- [ ] AC2: replay the canary\n- [ ] AC3: observe both events on dev",
        verdict,
    )

    assert [tick.label for tick in ticks] == ["AC2"]
    assert [item.label for item in unmet] == ["AC3"]
    proposed = [
        ModelAcceptanceState(
            label=label,
            proposed=True,
            accepted=True,
            proposed_by="author",
            accepted_by="reviewer",
        )
        for label in ("AC2", "AC3")
    ]
    decision, missing = decide_ticket(
        acs=proposed, dod_verify=verdict, criteria_note="", criteria_amendment=""
    )
    assert decision is EnumTicketDecision.OPEN
    assert [item.label for item in missing] == ["AC3"]
    assert "AC3" in {
        ac.id for requirement in contract.requirements for ac in requirement.acceptance
    }
    assert set(contract.delivers) == {"AC1", "AC2"}
