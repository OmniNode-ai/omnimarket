# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verifier-tag moves beside the gate pin, and private callers come from a setting (OMN-28193).

Every private repository name here is invented.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.overlay_documents.model_receipt_gate_private_callers_overlay import (
    ModelReceiptGatePrivateCallersOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_receipt_gate_pin_advance_compute.handlers.handler_receipt_gate_pin_advance import (
    HandlerReceiptGatePinAdvance,
)
from omnimarket.nodes.node_receipt_gate_pin_advance_compute.models import (
    EnumCallerVerdict,
    ModelCallerSnapshot,
    ModelCoreDevTag,
    ModelReceiptGatePinAdvanceRequest,
    ModelReceiptGatePinPolicy,
)
from omnimarket.nodes.node_receipt_gate_pin_advance_effect.policy_source import (
    load_contract_pin_policy,
    load_pin_policy,
)

pytestmark = pytest.mark.unit

NODE_NAME = "node_receipt_gate_pin_advance_compute"
NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
WORKFLOW = ".github/workflows/call-repo-evidence-gate.yml"
CONSTANTS = "tests/ci/pins.py"
GATE = "OmniNode-ai/omnibase_core/.github/workflows/receipt-gate.yml"
PRIVATE = "example-org/private-alpha"
OLD = ModelCoreDevTag(
    tag="dev-20261022114039-578228977721",
    commit_sha="5" * 40,
    receipt_gate_blob="a" * 40,
)
NEW = ModelCoreDevTag(
    tag="dev-20261030152335-66d35d2283c3",
    commit_sha="6" * 40,
    receipt_gate_blob="d" * 40,
)
VERIFIER_OLD = "dev-20261016000000-000000000001"
VERIFIER_NEW = "dev-20261101000000-000000000002"


def _caller(repository: str = PRIVATE) -> dict[str, Any]:
    return {
        "repository": repository,
        "base_branch": "main",
        "pin_sites": [
            {
                "path": WORKFLOW,
                "pattern": r"receipt-gate\.yml@(?P<ref>dev-\d{14}-[0-9a-f]{12})",
                "ref_form": "tag",
            }
        ],
        "verifier_pin_sites": [
            {
                "path": WORKFLOW,
                "pattern": r"^\s*verifier-tag: (?P<ref>dev-\d{14}-[0-9a-f]{12})$",
                "ref_form": "tag",
            },
            {
                "path": CONSTANTS,
                "pattern": r'^VERIFIER_TAG = "(?P<ref>dev-\d{14}-[0-9a-f]{12})"$',
                "ref_form": "tag",
            },
        ],
    }


class FakeStore:
    def __init__(self, document: dict[str, Any] | None) -> None:
        self.document = document
        self.read: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        self.read.append(overlay_id)
        return None if self.document is None else {"document": self.document}


def _policy_of(*callers: dict[str, Any]) -> ModelReceiptGatePinPolicy:
    base = load_contract_pin_policy()
    return ModelReceiptGatePinPolicy.model_validate(
        {**base.model_dump(mode="json"), "callers": list(callers)}
    )


def _snapshot(
    pinned: ModelCoreDevTag, verifier: str = VERIFIER_OLD
) -> ModelCallerSnapshot:
    return ModelCallerSnapshot(
        repository=PRIVATE,
        base_head_sha="c" * 40,
        files={
            WORKFLOW: f"    uses: {GATE}@{pinned.tag}\n    with:\n      verifier-tag: {verifier}\n",
            CONSTANTS: f'VERIFIER_TAG = "{verifier}"\n',
        },
    )


def _plan(snapshot: ModelCallerSnapshot, verifier: str = VERIFIER_NEW) -> Any:
    return (
        HandlerReceiptGatePinAdvance()
        .handle(
            ModelReceiptGatePinAdvanceRequest(
                policy=_policy_of(_caller()),
                core_tags=(OLD, NEW),
                newest_verifier_tag=verifier,
                callers=(snapshot,),
            )
        )
        .plans[0]
    )


def test_every_contract_caller_declares_a_verifier_tag_site() -> None:
    policy = load_contract_pin_policy()
    assert policy.verifier_repository == "OmniNode-ai/omnimarket"
    for caller in policy.callers:
        assert [s.path for s in caller.verifier_pin_sites][:1] == [WORKFLOW]


def test_verifier_tag_moves_beside_the_gate_pin_in_one_plan() -> None:
    plan = _plan(_snapshot(OLD))
    edits = {e.path: e.new_text for e in plan.edits}
    assert plan.verdict is EnumCallerVerdict.STALE
    assert f"{GATE}@{NEW.tag}" in edits[WORKFLOW]
    assert f"verifier-tag: {VERIFIER_NEW}" in edits[WORKFLOW]
    assert edits[CONSTANTS] == f'VERIFIER_TAG = "{VERIFIER_NEW}"\n'
    assert VERIFIER_NEW in plan.body


def test_verifier_tag_alone_behind_opens_no_pull_request() -> None:
    plan = _plan(_snapshot(NEW))
    assert plan.verdict is EnumCallerVerdict.CURRENT
    assert plan.edits == ()


def test_verifier_tag_never_moves_back() -> None:
    plan = _plan(_snapshot(OLD, verifier=VERIFIER_NEW), verifier=VERIFIER_OLD)
    assert VERIFIER_OLD not in "".join(e.new_text for e in plan.edits)
    assert [e.path for e in plan.edits] == [WORKFLOW]


def test_verifier_tag_site_that_does_not_match_refuses_with_no_edits() -> None:
    base = _snapshot(OLD)
    broken = base.model_copy(update={"files": {**base.files, CONSTANTS: "x = 1\n"}})
    plan = _plan(broken)
    assert plan.verdict is EnumCallerVerdict.PIN_SITE_UNMATCHED
    assert plan.edits == ()


def test_verifier_tag_is_required_when_a_caller_declares_its_site() -> None:
    with pytest.raises(ValueError, match="newest_verifier_tag"):
        ModelReceiptGatePinAdvanceRequest(
            policy=_policy_of(_caller()),
            core_tags=(OLD,),
            callers=(_snapshot(OLD),),
        )


def test_private_callers_setting_is_declared_settable_with_a_typed_document() -> None:
    contract = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text()
    )
    rows = [s for s in load_settable_settings(contract) if s.overlay_id == NODE_NAME]
    assert [(s.key, s.path, s.document_model) for s in rows] == [
        (
            "private_callers",
            "private_callers",
            f"{ModelReceiptGatePrivateCallersOverlay.__module__}:"
            f"{ModelReceiptGatePrivateCallersOverlay.__name__}",
        )
    ]
    assert rows[0].first_document == {}
    ModelReceiptGatePrivateCallersOverlay.model_validate(
        {"private_callers": [_caller()]}
    )
    with pytest.raises(ValueError, match="base_branch"):
        ModelReceiptGatePrivateCallersOverlay.model_validate(
            {"private_callers": [{"repository": PRIVATE}]}
        )


def test_loader_adds_the_stored_callers_for_the_verifier_tag_plan() -> None:
    store = FakeStore({"private_callers": [_caller()]})
    loaded = load_pin_policy(store=store, environ={})
    contract = load_contract_pin_policy()
    assert store.read == [NODE_NAME]
    assert loaded.policy.callers[:-1] == contract.callers
    assert loaded.policy.callers[-1].repository == PRIVATE
    assert loaded.private_callers_note == ""


@pytest.mark.parametrize("document", [None, {}])
def test_loader_says_the_private_setting_is_absent_so_no_verifier_tag_moves_there(
    document: dict[str, Any] | None,
) -> None:
    loaded = load_pin_policy(store=FakeStore(document), environ={})
    assert loaded.policy == load_contract_pin_policy()
    assert f"{NODE_NAME}.private_callers" in loaded.private_callers_note
    assert "absent" in loaded.private_callers_note


def test_loader_refuses_a_stored_caller_the_contract_already_declares_verifier_tag() -> (
    None
):
    public = load_contract_pin_policy().callers[0].repository
    with pytest.raises(ValueError, match="declared twice"):
        load_pin_policy(
            store=FakeStore({"private_callers": [_caller(public)]}), environ={}
        )
