# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118: the judge reads a node's contract-declared surface from the probe text; a silent runtime node is still refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_contract_surface import (
    HandlerContractSurface,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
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


NODES_ROOT = Path(__file__).resolve().parents[4] / "src/omnimarket/nodes"
MARKET = "OmniNode-ai/omnimarket"
# Nodes no runtime consumes a topic for: each contract says what runs it and what proves it.
DECLARING_NODES = (
    "node_lab_fill_temporal_effect",
    "node_linear_snapshot_effect",
    "node_queue_backfill_compute",
)
# Nodes that subscribe to a command topic: a declaration would let a test receipt stand in for the runtime log
# line the lab demands of a consumed node, so they carry none.
CONSUMED_NODES = (
    "node_pr_landing_heal_effect",
    "node_work_ledger_emit_effect",
)


def _contract(node: str) -> dict[str, Any]:
    document = yaml.safe_load((NODES_ROOT / node / "contract.yaml").read_text())
    assert isinstance(document, dict)
    return document


def _declared_line(node: str) -> str:
    """The probe's line for a declaring contract: the block as compact, key-sorted JSON."""
    block = json.dumps(
        _contract(node).get("lab_proof_surface"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"live-grep declared: {node} {block}"


@pytest.mark.parametrize("node", DECLARING_NODES)
def test_the_repository_contract_is_accepted_as_declared(node: str) -> None:
    verdict = HandlerContractSurface().classify(node, _contract(node))
    assert verdict.kind is EnumSurfaceKind.DECLARED, verdict.detail


@pytest.mark.parametrize("node", DECLARING_NODES)
def test_the_repository_contract_needs_a_receipt_at_the_exact_head(
    overlay: ModelLabProofJudgeOverlay, node: str
) -> None:
    probe = _probe(f"    runtime mentions [.]{node}[.]: 0", _declared_line(node))
    judge = HandlerChangedPathLive(overlay)

    proven = judge.handle(
        _request(MARKET, probe, node=node, receipts=(_receipt(MARKET, node),))
    )
    assert proven.verdict.value == "NOT_APPLICABLE", proven.evidence
    assert proven.matched_entries[0].node == node

    stale = _receipt(MARKET, node).model_copy(update={"head": "c" * 40})
    for receipts in ((), (stale,)):
        refused = judge.handle(_request(MARKET, probe, node=node, receipts=receipts))
        assert refused.verdict.value == "FAIL"
        assert refused.missing_proof_nodes == (node,)


@pytest.mark.parametrize("node", CONSUMED_NODES)
def test_a_consumed_repository_node_stays_judged_by_the_runtime(
    overlay: ModelLabProofJudgeOverlay, node: str
) -> None:
    contract = _contract(node)
    assert "lab_proof_surface" not in contract
    verdict = HandlerContractSurface().classify(node, contract)
    assert verdict.kind is EnumSurfaceKind.CONSUMED, verdict.detail

    result = HandlerChangedPathLive(overlay).handle(
        _request(
            MARKET,
            _probe(f"    runtime mentions [.]{node}[.]: 0"),
            node=node,
            receipts=(_receipt(MARKET, node),),
        )
    )
    assert result.verdict.value == "FAIL"
    assert result.unmatched_nodes == (node,)
