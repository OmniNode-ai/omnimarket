# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab pass proves runtime coverage, not which acceptance contract was verified."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.handlers.scm.handler_gateway_read_client import HandlerGatewayReadClient
from omnimarket.models.model_dod_verify_start_command import ModelDodVerifyStartCommand
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_dod_verify.services.durable_evidence_gate import (
    default_contract_path,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    bound_profile,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    handler_ticket_closer_scheduled as scheduled,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    GitCloneMergeReader,
)
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_gateway_open_prs as gateway,
)
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_watcher_merged_candidate_source as watcher,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_dod_verify_reading import (
    check,
    state,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_golden_chain_ticket_closer import (
    tick,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_ticket_reader import (
    BODY,
    Call,
)

pytestmark = pytest.mark.unit
TICKET = "OMN-23277"


class LabPass:
    def read(self) -> tuple[ModelRuntimeReceipt, ...]:
        return (
            ModelRuntimeReceipt(
                kind=EnumRuntimeReceiptKind.LAB_PASS, passed=True, revision=gateway.SHA
            ),
        )


@pytest.mark.parametrize(
    "case",
    [
        "current",
        "descendant",
        "unread_ancestry",
        "missing_clone",
        "wrong_owner",
        "wrong_repository",
        "missing_repository",
        "wrong_revision",
        "missing_revision",
        "edited_criteria",
        "error",
        "other_contract",
    ],
)
async def test_lab_pass_cannot_replace_the_verifier_subject(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = gateway.scope()
    clone = tmp_path / "omnimarket"
    (clone / ".git").mkdir(parents=True)
    path = tmp_path / ".claude_scratch" / "pr-watcher" / "state.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(watcher, "load_scope_overlay", lambda: scope)
    watcher._state(path, watcher.MERGED)
    monkeypatch.setattr(bound_profile, "load_scope_overlay", lambda: scope)
    monkeypatch.setattr(
        scheduled,
        "bound_closer_parts",
        partial(bound_profile.bound_closer_parts, clock=lambda: watcher.NOW),
    )
    monkeypatch.setattr(bound_profile, "build_runtime_receipts", lambda _: LabPass())
    located = {} if case == "missing_clone" else {TICKET: (str(clone), gateway.SHA)}
    monkeypatch.setattr(GitCloneMergeReader, "merge_many", lambda *_: located)

    def contains(*, change_sha: str, revision: str) -> bool | None:
        if revision == "d" * 40:
            return None
        return change_sha in {gateway.SHA, "abc123"} and revision in {
            gateway.SHA,
            "c" * 40,
        }

    monkeypatch.setattr(GitRevisionContainment, "contains", staticmethod(contains))
    monkeypatch.setattr(
        HandlerGatewayReadClient, "read", staticmethod(gateway.FakeGateway().read)
    )
    call = Call()

    def ticket(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        answer = call(request)
        if request.operation.value == "transition":
            call.state = request.state
        return answer

    overrides: dict[str, dict[str, object]] = {
        "descendant": {"contract_commit_sha": "c" * 40},
        "unread_ancestry": {"contract_commit_sha": "d" * 40},
        "wrong_owner": {"contract_repository": "other/omnimarket"},
        "wrong_repository": {"contract_repository": gateway.slug("other")},
        "missing_repository": {"contract_repository": None},
        "wrong_revision": {"contract_commit_sha": "b" * 40},
        "missing_revision": {"contract_commit_sha": None},
        "edited_criteria": {
            "criteria_revision": criteria_revision(BODY.replace("works", "changed"))
        },
        "error": {"error_message": "EVIDENCE_CHECK_FAILED"},
        "other_contract": {"contract_repo_path": default_contract_path("OMN-2")},
    }

    def verify(command: ModelDodVerifyStartCommand) -> ModelDodVerifyState:
        fields: dict[str, object] = {
            "ticket_id": TICKET,
            "correlation_id": command.correlation_id,
            "status": EnumDodVerifyStatus.VERIFIED,
            "verified_count": 1,
            "behavior_proving_count": 1,
            "contract_source": EnumDodContractSource.PRODUCT_REPOSITORY,
            "contract_repository": gateway.slug("omnimarket"),
            "contract_commit_sha": gateway.SHA,
            "contract_repo_path": default_contract_path(TICKET),
            "criteria_revision": criteria_revision(BODY),
            **overrides.get(case, {}),
        }
        return state(
            [check("proof", EnumEvidenceCheckStatus.VERIFIED, ("AC1",))], **fields
        )

    monkeypatch.setattr(bound_profile, "bus_ticket_call", lambda **_: ticket)
    monkeypatch.setattr(HandlerDodVerify, "handle", staticmethod(verify))
    result = await scheduled.HandlerTicketCloserScheduled(
        schedule=gateway.contract_schedule(),
        environ={"TEST_HOME": str(tmp_path)},
        run_budget_seconds=540,
        monotonic=lambda: 0.0,
    ).handle(tick(watcher.NOW))
    assert result is not None
    assert result.examined == 1
    expected = case in {"current", "descendant"}
    assert result.flipped == int(expected)
    writes = [
        request.operation.value
        for request in call.requests
        if request.operation.value != "read"
    ]
    assert writes == (["comment", "transition"] if expected else [])
