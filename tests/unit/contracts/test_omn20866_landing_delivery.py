# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A landing replay cannot discharge the later dev observation."""

from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.models.ticket.model_contract_dod_item import BINDS_AC_LABEL_RE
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


def _label(raw: str) -> str:
    match = BINDS_AC_LABEL_RE.match(raw.strip())
    return f"{match[1]}{int(match[2])}".upper() if match else raw.strip().upper()


def _assert_live_criterion_stays_open(contract: ModelTicketContract) -> None:
    """AC3 is read on a live lane, so nothing in the contract may claim it."""
    delivered = {_label(label) for label in contract.delivers}
    assert "AC3" not in delivered, "AC3 is named in delivers"
    binding = [
        item.id
        for item in contract.dod_evidence
        if "AC3" in {_label(label) for label in item.binds_ac}
    ]
    assert not binding, f"AC3 is bound by evidence items: {binding}"
    provenance = contract.context.get("ac_binding_provenance", {})
    accepted = [
        item_id
        for item_id, records in provenance.items()
        if "AC3" in {_label(record["label"]) for record in records}
    ]
    assert not accepted, f"AC3 has an acceptance record: {accepted}"
    assert delivered, "delivers is empty"
    checked = {
        _label(label)
        for item in contract.dod_evidence
        if item.checks
        for label in item.binds_ac
    }
    unproven = sorted(delivered - checked)
    assert not unproven, f"delivered labels with no checked evidence: {unproven}"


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
    _assert_live_criterion_stays_open(contract)


def test_the_recheck_criterion_is_bound_to_the_ticket_falsifier() -> None:
    path = Path(__file__).resolve().parents[3] / "contracts" / "OMN-20866.yaml"
    contract = ModelTicketContract.from_yaml(path.read_text(encoding="utf-8"))
    criterion = next(
        ac
        for requirement in contract.requirements
        for ac in requirement.acceptance
        if ac.id == "AC5"
    )
    command = criterion.statement.partition("-- falsifier: `")[2].partition("`")[0]
    for name in ("test_mutation_gate", "test_pending_command", "test_action_gate"):
        assert name in command
    assert command in {item.command for item in contract.evidence_requirements}
    assert any(
        command == check.check_value
        for item in contract.dod_evidence
        if "AC5" in item.binds_ac
        for check in item.checks
    )


def _committed() -> ModelTicketContract:
    path = Path(__file__).resolve().parents[3] / "contracts" / "OMN-20866.yaml"
    return ModelTicketContract.from_yaml(path.read_text(encoding="utf-8"))


def _also_binding_ac3(item_id: str) -> ModelTicketContract:
    contract = _committed()
    assert item_id in {item.id for item in contract.dod_evidence}
    items = [
        item.model_copy(update={"binds_ac": [*item.binds_ac, "AC3"]})
        if item.id == item_id
        else item
        for item in contract.dod_evidence
    ]
    return contract.model_copy(update={"dod_evidence": items})


def _delivering(*labels: str) -> ModelTicketContract:
    return _committed().model_copy(update={"delivers": labels})


def _accepting_ac3() -> ModelTicketContract:
    contract = _committed()
    provenance = {
        **contract.context.get("ac_binding_provenance", {}),
        "dod-omn20866-ac2": [{"label": "AC3"}],
    }
    context = {**contract.context, "ac_binding_provenance": provenance}
    return contract.model_copy(update={"context": context})


@pytest.mark.parametrize("delivered", ["AC5", "AC6"])
def test_the_live_criterion_guard_outlives_the_delivered_list(delivered: str) -> None:
    _assert_live_criterion_stays_open(_delivering(delivered))


@pytest.mark.parametrize(
    ("wrong", "reason"),
    [
        pytest.param(
            lambda: _delivering("AC6", "AC3"),
            "AC3 is named in delivers",
            id="delivers-ac3",
        ),
        pytest.param(
            lambda: _also_binding_ac3("dod-omn20866-ac2"),
            "AC3 is bound by evidence items",
            id="replay-binds-ac3",
        ),
        pytest.param(
            lambda: _also_binding_ac3(
                "dod-omn20866-deploy-withheld-reason-on-transitions"
            ),
            "AC3 is bound by evidence items",
            id="superseded-item-binds-ac3",
        ),
        pytest.param(_accepting_ac3, "AC3 has an acceptance record", id="ac3-accepted"),
        pytest.param(_delivering, "delivers is empty", id="delivers-nothing"),
        pytest.param(
            lambda: _delivering("AC7"),
            "delivered labels with no checked evidence",
            id="delivers-unbound",
        ),
    ],
)
def test_the_live_criterion_guard_refuses_a_wrong_contract(
    wrong: Callable[[], ModelTicketContract], reason: str
) -> None:
    with pytest.raises(AssertionError, match=reason):
        _assert_live_criterion_stays_open(wrong())
