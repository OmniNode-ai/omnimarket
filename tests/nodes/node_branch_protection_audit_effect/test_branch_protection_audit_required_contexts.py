# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The audit event carries each audited branch's required contexts (OMN-26316).

The required-contexts projection folds the audit event, so the event has to name the contexts it read per repository
and branch, and the time it audited at, which is the projection's ordering authority.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_branch_protection_audit_effect.handlers.handler_branch_protection_audit import (
    HandlerBranchProtectionAudit,
)
from omnimarket.nodes.node_branch_protection_audit_effect.models import (
    ModelBranchProtectionAuditRequest,
    ModelBranchProtectionAuditResult,
)
from omnimarket.nodes.node_branch_protection_audit_effect.models.model_branch_protection_snapshot import (
    protection_key,
    repo_key,
    review_rules_key,
    rulesets_key,
)
from tests.nodes.node_branch_protection_audit_effect.audit_fixtures import (
    GQL_RULES,
    ORDINARY_REPO,
    ORG,
    POLICY,
    PROTECTION_CI_SUMMARY,
    REPO_SETTINGS,
    RULESET_MERGE_QUEUE_DISABLED,
    snapshot,
)

pytestmark = pytest.mark.unit


def _result(
    audited_at: str = "2026-12-09T22:30:00Z",
) -> ModelBranchProtectionAuditResult:
    fixtures = {
        protection_key(ORG, ORDINARY_REPO, "main"): PROTECTION_CI_SUMMARY,
        repo_key(ORG, ORDINARY_REPO): REPO_SETTINGS,
        rulesets_key(ORG, ORDINARY_REPO): [RULESET_MERGE_QUEUE_DISABLED],
        review_rules_key(ORG, ORDINARY_REPO): GQL_RULES,
    }
    request = ModelBranchProtectionAuditRequest(
        policy=POLICY.model_copy(update={"repos": (ORDINARY_REPO,)}),
        snapshot=snapshot(ORDINARY_REPO, fixtures),
        org=ORG,
        branches=("main",),
        audited_at=audited_at,
    )
    return HandlerBranchProtectionAudit().handle(request)


def test_the_result_names_the_required_contexts_of_each_audited_branch() -> None:
    result = _result()
    assert len(result.required_contexts) == 1
    entry = result.required_contexts[0]
    assert (entry.repo, entry.branch) == (ORDINARY_REPO, "main")
    assert "CI Summary" in entry.contexts


def test_the_result_carries_the_time_it_audited_at() -> None:
    assert _result("2026-12-09T22:30:00Z").audited_at == "2026-12-09T22:30:00Z"
