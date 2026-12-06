# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26316: the contract declares the criteria its ticket carries, AC1 to AC4, word for word.

The ticket's four criteria were rewritten after the contract recorded the earlier
wording of its labels, so the requirements block described criteria the ticket no
longer has. The contract now declares the live text, binds each label by item and
the test reads the contract against the ticket body as read from Linear.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26316.yaml"
_LABELS = ("AC1", "AC2", "AC3", "AC4")
_CRITERIA = (
    "AC1: the call the runtime blocks on before it serves /health is measured from a reproduction on a lab host at omnimarket 9f421237 and named in the PR body under a section headed Measured startup block, with a stack or task-dump excerpt, the host and the UTC read time -- falsifier: onex scm pr-view of the PR shows no section headed Measured startup block holding a stack excerpt and a UTC read time",
    "AC2: a regression test built from the recorded 09:10Z job record and agent journal excerpt (fixture path named in the PR) shows that a runtime whose slow startup subsystem never completes still serves /health inside the compose start period and reports degraded with a typed reason -- falsifier: uv run pytest tests -q -k startup_health_degraded fails at origin/main or origin/dev and passes on the PR branch",
    "AC3: the health gate, the boot guard, the compose wait and the compose start period are unchanged by the PR -- falsifier: git diff origin/dev --stat on the PR branch lists no health gate setting, no boot guard file, no compose file and no wait setting, run with uv run pytest tests -q -k startup_health_degraded",
    "AC4: after the deploy agent applies the branch on dev, docker health of omninode-runtime leaves starting inside the start period and the job record shows no boot guard restore for that roll -- falsifier: docker inspect health of omninode-runtime on omni-201 still reads starting after the start period or the job record under jobs-dev shows a restore of onex-boot-good",
)
_TICKET_BODY = "## Acceptance criteria\n\n" + "".join(f"- [ ] {c}\n" for c in _CRITERIA)


def _contract() -> dict:
    return yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))


def test_requirements_declare_the_live_criteria_word_for_word() -> None:
    declared = {
        ac["id"]: ac["statement"]
        for req in _contract()["requirements"]
        for ac in req["acceptance"]
    }
    assert declared == dict(zip(_LABELS, _CRITERIA, strict=True))


def test_every_live_label_is_bound_by_an_item() -> None:
    bound = {
        label
        for item in _contract()["dod_evidence"]
        for label in item.get("binds_ac") or []
    }
    assert set(_LABELS) <= bound


def test_contract_has_no_drift_from_the_ticket_body() -> None:
    contract = _contract()
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-26316", _TICKET_BODY)
    assert [d.summary() for d in drift] == []


def test_seeded_control_a_reworded_criterion_is_not_the_live_text() -> None:
    contract = _contract()
    first = contract["requirements"][0]["acceptance"][0]
    first["statement"] = first["statement"].replace("measured", "guessed")
    declared = [
        ac["statement"] for req in contract["requirements"] for ac in req["acceptance"]
    ]
    assert declared != list(_CRITERIA)
