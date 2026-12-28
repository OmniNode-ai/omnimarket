# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118: the judge reads a node's contract-declared surface from the probe text; a silent runtime node is still refused."""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_changed_path_live import (
    ModelChangedPathLiveRequest,
    ModelSubstituteReceipt,
)
from omnimarket.nodes.node_lab_proof_judge_compute.overlay import (
    ModelLabProofJudgeOverlay,
    load_example_overlay,
)

HEAD = "b" * 40
NODE = "node_board_probe_effect"
BLOCK = json.dumps(
    {
        "runs_by": "workflow",
        "reason": "Runs from the chain canary workflow; no runtime consumes a topic for it.",
        "substitute_proof": {
            "how": "its own tests at the head",
            "host_classes": ["lab"],
        },
    }
)


@pytest.fixture
def overlay() -> ModelLabProofJudgeOverlay:
    return load_example_overlay()


def _probe(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _request(
    repo: str,
    probe: str,
    node: str = NODE,
    receipts: tuple[ModelSubstituteReceipt, ...] = (),
) -> ModelChangedPathLiveRequest:
    pkg = repo.rsplit("/", 1)[-1]
    return ModelChangedPathLiveRequest(
        repo=repo,
        pr_number=6848,
        head=HEAD,
        changed_paths=(f"src/{pkg}/nodes/{node}/contract.yaml",),
        probe=probe,
        substitute_receipts=receipts,
    )


def _receipt(repo: str, node: str = NODE) -> ModelSubstituteReceipt:
    return ModelSubstituteReceipt(
        receipt_id=f"{node}-{HEAD[:12]}-labhost",
        repo=repo,
        node=node,
        head=HEAD,
        host="labhost",
        host_class="lab",
        command="pytest",
        exit_code=0,
        finished_at="2026-12-21T14:00:00+00:00",
        log_path="/tmp/x.log",
    )


SILENT = f"    runtime mentions [.]{NODE}[.]: 0"
DECLARES = f"live-grep declared: {NODE} {BLOCK}"
REPO = "OmniNode-ai/omnibase_infra"


def test_measured_case_repo_without_overlay_declaration_is_judged_by_the_contract(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    """omnibase_infra#6848: a repository the overlay does not name, a silent node whose contract declares itself."""
    result = HandlerChangedPathLive(overlay).handle(
        _request(REPO, _probe(SILENT, DECLARES), receipts=(_receipt(REPO),))
    )
    assert result.verdict.value == "NOT_APPLICABLE"
    assert result.ok is True
    assert result.matched_entries[0].node == NODE
    assert result.matched_entries[0].runs_by == "workflow"


def test_declared_node_without_a_receipt_is_still_refused(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    result = HandlerChangedPathLive(overlay).handle(
        _request(REPO, _probe(SILENT, DECLARES))
    )
    assert result.verdict.value == "FAIL"
    assert result.missing_proof_nodes == (NODE,)


def test_receipt_for_another_head_or_a_failed_run_does_not_count(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    other = _receipt(REPO).model_copy(update={"exit_code": 1})
    result = HandlerChangedPathLive(overlay).handle(
        _request(REPO, _probe(SILENT, DECLARES), receipts=(other,))
    )
    assert result.verdict.value == "FAIL"


def test_a_silent_runtime_node_with_no_declaration_is_still_refused_in_the_lab(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    """A node that has a consumer topic but logged nothing declares nothing outside the runtime: refused as before."""
    result = HandlerChangedPathLive(overlay).handle(
        _request("OmniNode-ai/omnimarket", _probe(SILENT), node=NODE)
    )
    assert result.verdict.value == "FAIL"
    assert result.unmatched_nodes == (NODE,)


def test_a_repository_with_no_declaration_at_all_is_still_refused(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    result = HandlerChangedPathLive(overlay).handle(_request(REPO, _probe(SILENT)))
    assert result.verdict.value == "FAIL"
    assert "no not-applicable declaration" in result.evidence


def test_an_unreadable_declaration_counts_as_no_declaration(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    broken = f'live-grep declared: {NODE} {{"runs_by": "never"}}'
    result = HandlerChangedPathLive(overlay).handle(
        _request(REPO, _probe(SILENT, broken), receipts=(_receipt(REPO),))
    )
    assert result.verdict.value == "FAIL"
    assert "does not read" in result.evidence


def test_a_live_node_needs_no_declaration(overlay: ModelLabProofJudgeOverlay) -> None:
    live = f"    runtime mentions [.]{NODE}[.]: 4"
    result = HandlerChangedPathLive(overlay).handle(_request(REPO, _probe(live)))
    assert result.verdict.value == "PASS"
