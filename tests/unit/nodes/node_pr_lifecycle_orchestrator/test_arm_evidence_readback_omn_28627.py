# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sweep's arm still waits on the repository evidence checks.

The arm gate no longer carries a companion fact, so the live read-back of the
two repository evidence checks is a condition of its own before an arm. It
refuses a missing check, a second run that failed and a read that failed, and a
report-only pass makes no read.
"""

from __future__ import annotations

import pytest

from omnimarket.events.pr_arm_gate import (
    EnumArmActionMode,
    EnumArmDecision,
    ModelArmGatePolicy,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
    HandlerPrLifecycleOrchestrator,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.pr_evidence_readback import (
    PrEvidenceReadback,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.protocols.protocol_sub_handlers import (
    PrRecord,
    TriageRecord,
)
from tests.helpers.pr_merge_round import sweep_container

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omniclaude"
_PR = 7
_VERIFY = "repo-evidence / verify"
_DOD = "repo-evidence / dod-verify"
_ENFORCE = ModelArmGatePolicy(action_mode=EnumArmActionMode.ENFORCE, kill_switch=False)


def _check(name: str, conclusion: str = "SUCCESS") -> dict[str, object]:
    return {"name": name, "status": "COMPLETED", "conclusion": conclusion}


class _Fetcher:
    def __init__(self, checks: list[dict[str, object]] | None) -> None:
        self.checks = checks
        self.reads = 0

    def fetch_pr(self, repo: str, pr_number: int) -> dict[str, object]:
        self.reads += 1
        if self.checks is None:
            raise RuntimeError("the read failed")
        return {
            "headRefOid": "a" * 40,
            "title": "fix(OMN-28627): x",
            "body": "",
            "state": "OPEN",
            "statusCheckRollup": self.checks,
        }


class _Bus:
    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        return None


async def _decide(fetcher: _Fetcher, policy: ModelArmGatePolicy) -> EnumArmDecision:
    handler = HandlerPrLifecycleOrchestrator(
        event_bus=_Bus(),
        arm_gate=HandlerPrArmGate(),
        pr_evidence_readback=PrEvidenceReadback(fetcher=fetcher),
        container=sweep_container(),
    )
    return await handler._evaluate_arm_gate(
        pr=TriageRecord(pr_number=_PR, repo=_REPO),
        pr_record=PrRecord(
            pr_number=_PR,
            repo=_REPO,
            is_draft=False,
            merge_state_status="CLEAN",
            checks_status="success",
        ),
        policy=policy,
    )


async def test_passing_evidence_checks_arm() -> None:
    fetcher = _Fetcher([_check(_VERIFY), _check(_DOD)])
    assert await _decide(fetcher, _ENFORCE) is EnumArmDecision.ARM
    assert fetcher.reads == 1


@pytest.mark.parametrize(
    "checks",
    [
        pytest.param([_check(_VERIFY)], id="missing"),
        pytest.param(
            [_check(_VERIFY), _check(_DOD), _check(_DOD, "FAILURE")],
            id="two-runs-one-failed",
        ),
        pytest.param(None, id="read-failed"),
    ],
)
async def test_the_evidence_checks_refuse_on_their_own(
    checks: list[dict[str, object]] | None,
) -> None:
    fetcher = _Fetcher(checks)
    assert await _decide(fetcher, _ENFORCE) is EnumArmDecision.WITHHOLD
    assert fetcher.reads == 1


async def test_a_report_only_pass_makes_no_read() -> None:
    fetcher = _Fetcher(None)
    decision = await _decide(fetcher, ModelArmGatePolicy())
    assert decision is EnumArmDecision.WITHHOLD
    assert fetcher.reads == 0
