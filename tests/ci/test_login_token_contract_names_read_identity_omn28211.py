# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node that asks for the person's GitHub token says which of its calls need the person (OMN-28211).

The person's login has 5,000 calls an hour for every machine together, and programs that read with it used it up. The
reader App has 15,000. A contract that declares the ``GITHUB_TOKEN`` secret must carry a ``github_identity`` block: its
reads then go out as the App and only the operations it lists as personal use the login. The nodes that do not yet are
listed here; the list only gets shorter.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"

STILL_ON_THE_LOGIN = frozenset(
    {
        "node_branch_protection_audit_effect",
        "node_ci_fix_effect",
        "node_ci_rerun_effect",
        "node_deep_dive_report_effect",
        "node_dod_criteria_check_effect",
        "node_e2e_bridge_effect",
        "node_github_diff_effect",
        "node_github_pr_poller_effect",
        "node_github_review_effect",
        "node_github_schedule_observer_effect",
        "node_job_log_filler_effect",
        "node_lab_receipt_check_effect",
        "node_linear_triage",
        "node_merge_sweep_auto_merge_arm_effect",
        "node_merge_sweep_compute",
        "node_platform_readiness",
        "node_pr_delegated_fix_effect",
        "node_pr_landing_github_effect",
        "node_pr_lifecycle_fix_effect",
        "node_pr_watch_orchestrator",
        "node_prod_promotion_grant_resolver_effect",
        "node_prod_runtime_argocd_sync_effect",
        "node_receipt_gate_pin_advance_effect",
        "node_thread_reply_effect",
        "node_verification_receipt_generator",
    }
)


def login_only(contracts: dict[str, str]) -> set[str]:
    """The nodes whose contract takes the person's token and names no read identity."""
    found = set()
    for node, text in contracts.items():
        document = yaml.safe_load(text)
        if not isinstance(document, dict):
            continue
        secrets = document.get("secrets")
        takes_login = isinstance(secrets, dict) and "GITHUB_TOKEN" in secrets
        if takes_login and "github_identity" not in document:
            found.add(node)
    return found


def test_no_new_node_reads_github_on_the_login() -> None:
    contracts = {
        path.parent.name: path.read_text(encoding="utf-8")
        for path in NODES.glob("*/contract.yaml")
        if "GITHUB_TOKEN" in path.read_text(encoding="utf-8")
    }

    new = login_only(contracts) - STILL_ON_THE_LOGIN

    assert not new, (
        f"{sorted(new)}: the contract declares GITHUB_TOKEN and no github_identity block, so its reads spend the "
        "person's 5,000 calls an hour. Copy the block of node_github_repo_gateway_effect and list only the writes "
        "under personal_operations."
    )


def test_the_rule_refuses_a_login_only_contract_and_accepts_a_declared_one() -> None:
    bare = "secrets:\n  GITHUB_TOKEN: {required: true}\n"

    assert login_only({"bare": bare}) == {"bare"}
    assert login_only({"declared": bare + "github_identity: {app: {}}\n"}) == set()
    assert login_only({"other": "secrets:\n  LINEAR_API_KEY: {}\n"}) == set()
