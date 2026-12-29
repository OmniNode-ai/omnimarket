# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Before a runtime is taken, the judge says which changed nodes stop the run, and the prover starts none (OMN-23642)."""

from __future__ import annotations

import io
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.models.model_lab_prejudge_result import ModelLabPrejudgeResult
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_changed_path_live import (
    ModelChangedPathLiveRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_substitute_receipt import (
    ModelSubstituteReceipt,
)
from omnimarket.nodes.node_lab_proof_judge_compute.overlay import (
    NODE_NAME,
    ModelLabProofJudgeOverlay,
    load_example_overlay,
)
from omnimarket.nodes.node_lab_proof_judge_compute.runtime_lab_proof_judge import main
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_prover import (
    HandlerPrLandingLabProver,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.models.model_landing_lab_prover import (
    ModelLandingLabProverRequest,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
HEAD = "a" * 40
LISTED = "node_overlay_drift_effect"  # in the example overlay's declaration
UNDECLARED = "node_nobody_consumes_effect"
CONSUMED = "node_wired_effect"
LOCAL = "node_local_compute"

CONTRACTS: dict[str, dict[str, Any]] = {
    LISTED: {"runtime_profiles": ["effects"]},
    UNDECLARED: {"runtime_profiles": ["effects"]},
    CONSUMED: {"event_bus": {"subscribe_topics": ["onex.evt.x.y.v1"]}},
    LOCAL: {},
}


@pytest.fixture(scope="module")
def overlay() -> ModelLabProofJudgeOverlay:
    return load_example_overlay()


def _path(node: str) -> str:
    return f"src/omnimarket/nodes/{node}/handlers/handler_x.py"


def _receipt(node: str, head: str = HEAD) -> ModelSubstituteReceipt:
    return ModelSubstituteReceipt(
        receipt_id=f"{node}-{head[:12]}",
        repo=REPO,
        node=node,
        head=head,
        host="lab-host",
        host_class="lab",
        command="uv run pytest",
        exit_code=0,
        finished_at=datetime(2026, 12, 29, tzinfo=UTC),
        log_path="/logs/x.log",
    )


def _request(
    nodes: tuple[str, ...],
    contracts: dict[str, dict[str, Any]],
    receipts: tuple[ModelSubstituteReceipt, ...] = (),
) -> ModelChangedPathLiveRequest:
    return ModelChangedPathLiveRequest(
        repo=REPO,
        pr_number=7,
        head=HEAD,
        changed_paths=tuple(_path(n) for n in nodes),
        head_contracts=contracts,
        substitute_receipts=receipts,
    )


def _answer(
    overlay: ModelLabProofJudgeOverlay, request: ModelChangedPathLiveRequest
) -> ModelLabPrejudgeResult:
    answer = HandlerChangedPathLive(overlay).handle(request).prejudge
    assert answer is not None
    return answer


def _judge(
    overlay: ModelLabProofJudgeOverlay,
    nodes: tuple[str, ...],
    receipts: tuple[ModelSubstituteReceipt, ...] = (),
) -> ModelLabPrejudgeResult:
    contracts = {n: CONTRACTS[n] for n in nodes if n in CONTRACTS}
    return _answer(overlay, _request(nodes, contracts, receipts))


def test_every_unlisted_and_unproven_node_is_named(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    result = _judge(overlay, (LISTED, UNDECLARED, CONSUMED, LOCAL))
    assert result.unlisted_nodes == (LOCAL, UNDECLARED, CONSUMED)
    assert result.undeclared_nodes == (UNDECLARED,)
    assert result.missing_proof_nodes == (LISTED,)
    assert result.can_pass is False
    assert UNDECLARED in result.evidence
    assert LISTED in result.evidence


def test_a_node_the_runtime_shows_does_not_stop_the_run(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    result = _judge(overlay, (CONSUMED, LOCAL))
    assert result.can_pass is True
    assert result.undeclared_nodes == ()


def test_a_listed_node_needs_a_receipt_at_this_head(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    stale = _judge(overlay, (LISTED,), (_receipt(LISTED, "b" * 40),))
    assert stale.missing_proof_nodes == (LISTED,)
    assert stale.can_pass is False
    assert _judge(overlay, (LISTED,), (_receipt(LISTED),)).can_pass is True


def test_a_contract_declared_surface_needs_its_proof(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    block = {
        "runs_by": "command",
        "reason": "runs from a command",
        "substitute_proof": {"how": "own run", "host_classes": ["lab"]},
    }
    contracts = {UNDECLARED: {"lab_proof_surface": block}}
    result = _answer(overlay, _request((UNDECLARED,), contracts))
    assert result.undeclared_nodes == ()
    assert result.missing_proof_nodes == (UNDECLARED,)


def test_a_node_absent_at_the_head_and_a_test_path_are_not_judged(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    paths = (
        _path("node_deleted_effect"),
        f"src/omnimarket/nodes/{UNDECLARED}/tests/test_x.py",
    )
    request = ModelChangedPathLiveRequest(
        repo=REPO,
        pr_number=7,
        head=HEAD,
        changed_paths=paths,
        head_contracts={UNDECLARED: CONTRACTS[UNDECLARED]},
    )
    result = _answer(overlay, request)
    assert result.can_pass is True
    assert result.unlisted_nodes == ()


class _Port:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def probe(self, lease_id: int) -> tuple[bool, bool]:
        return (False, False)

    def read_result(self, lease_id: int) -> Any:
        return None

    def kill(self, lease_id: int) -> dict[str, list[int]]:
        return {}

    def mark_released(self, lease_id: int, now: str) -> None:
        self.calls.append("release")

    def save_state(self, state: dict[str, Any]) -> None:
        self.calls.append("save")

    def spawn(self, lease_id: int, repo: str, job: dict[str, Any]) -> int | None:
        self.calls.append("spawn")
        self.job = job
        return 4242


def _step(*prejudged: ModelLabPrejudgeResult) -> tuple[_Port, Any]:
    port = _Port()
    prs = [
        {
            "pr": f"OmniNode-ai/omnimarket#{n}",
            "head_sha": HEAD,
            "state": "open",
            "runtime": True,
            "ci": "green",
            "merge_state": "clean",
            "suspensions": ["gate"],
            "collaborator": False,
            "created_at": f"2026-12-14T00:00:0{n % 10}Z",
        }
        for n in (7, 8)
    ]
    container: Any = SimpleNamespace(get_service=lambda _key: port)
    result = HandlerPrLandingLabProver(container).handle(
        ModelLandingLabProverRequest(
            state={},
            prs=prs,
            now="2026-12-29T00:00:00Z",
            ledger_path="ledger",
            lab_repos=["omnimarket"],
            prejudged=list(prejudged),
        )
    )
    return port, result


def test_the_prover_starts_no_run_for_an_undeclared_changed_node(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    refused = _judge(overlay, (UNDECLARED,))
    port, result = _step(refused, refused.model_copy(update={"pr_number": 8}))
    assert "spawn" not in port.calls
    assert result.next_state["leases"] == {}
    assert [(o.kind, o.subject) for o in result.outcomes] == [
        ("lab_refused", "omnimarket#7"),
        ("lab_refused", "omnimarket#8"),
    ]
    assert UNDECLARED in result.outcomes[0].detail


def test_the_prover_runs_the_others_and_ignores_a_reading_of_another_head(
    overlay: ModelLabProofJudgeOverlay,
) -> None:
    refused = _judge(overlay, (UNDECLARED,))
    port, _ = _step(refused)
    assert [c["pr"] for c in port.job["candidates"]] == [8]
    port, _ = _step(refused.model_copy(update={"head": "b" * 40}))
    assert [c["pr"] for c in port.job["candidates"]] == [7, 8]


def test_the_command_answers_before_a_runtime_is_taken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "settings"
    (root / NODE_NAME).mkdir(parents=True)
    example = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes" / NODE_NAME
    shutil.copy(example / "overlay.example.yaml", root / NODE_NAME / "overlay.yaml")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.setenv("LAB_PROOF_JUDGE_RECEIPTS_ROOT", str(tmp_path / "receipts"))
    request = _request((UNDECLARED,), {UNDECLARED: CONTRACTS[UNDECLARED]})
    monkeypatch.setattr("sys.stdin", io.StringIO(request.model_dump_json()))
    assert main(["changed-path-live"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False
    assert answer["prejudge"]["undeclared_nodes"] == [UNDECLARED]
