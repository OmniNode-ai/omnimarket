"""The DoD sweep reads every repository's contract for a ticket (OMN-25104).

OMN-25104's criteria are bound across two repositories: omnimarket's contract
binds AC1, AC2 and AC5, omnidash's binds AC3 and AC6. A sweep that reads only
one repository's contract sees half the bindings.
"""

from __future__ import annotations

import json
from pathlib import Path

from omnimarket.nodes.node_dod_sweep_orchestrator.handlers.handler_dod_sweep_orchestrator import (
    HandlerDodSweepOrchestrator,
)
from omnimarket.nodes.node_dod_sweep_orchestrator.models.model_dod_sweep_orchestrator_request import (
    ModelDodSweepOrchestratorRequest,
)
from omnimarket.nodes.node_dod_sweep_orchestrator.models.model_dod_sweep_orchestrator_result import (
    ModelDodSweepOrchestratorResult,
)

_TICKET = "OMN-25104"


def _write_contract(root: Path, bound: dict[str, list[str]]) -> None:
    (root / "contracts").mkdir(parents=True)
    items = "".join(
        f"  - id: {item}\n    binds_ac:\n"
        + "".join(f"      - {label}\n" for label in labels)
        for item, labels in bound.items()
    )
    (root / "contracts" / f"{_TICKET}.yaml").write_text(
        f"ticket_id: {_TICKET}\ndod_evidence:\n{items}", encoding="utf-8"
    )


def _sweep(
    tmp_path: Path, primary: Path, others: tuple[Path, ...]
) -> ModelDodSweepOrchestratorResult:
    return HandlerDodSweepOrchestrator().handle(
        ModelDodSweepOrchestratorRequest(
            scope=_TICKET,
            contract_root=str(primary),
            contract_roots=tuple(str(p) for p in others),
            evidence_root=str(tmp_path / "evidence"),
            enabled_checks=("contract_exists", "receipt_exists"),
        )
    )


def test_sweep_merges_bindings_of_both_repository_contracts(tmp_path: Path) -> None:
    omnimarket = tmp_path / "omnimarket"
    omnidash = tmp_path / "omnidash"
    _write_contract(omnimarket, {"dod-ac1": ["AC1"], "dod-ac2": ["AC2", "AC5"]})
    _write_contract(omnidash, {"dod-ac3": ["AC3"], "dod-ac6": ["AC6"]})

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "verified"
    receipt = json.loads(Path(result.receipt_path).read_text(encoding="utf-8"))
    by_id = {c["id"]: c["details"] for c in receipt["checks"]}
    assert by_id["receipt_exists"]["contract_count"] == "2"
    assert by_id["receipt_exists"]["dod_evidence_count"] == "4"
    assert by_id["receipt_exists"]["bound_acs"] == "AC1,AC2,AC3,AC5,AC6"
    assert (
        str(omnidash / "contracts" / f"{_TICKET}.yaml")
        in by_id["contract_exists"]["paths"]
    )


def test_sweep_finds_contract_only_the_second_repository_carries(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    (omnimarket / "contracts").mkdir(parents=True)
    omnidash = tmp_path / "omnidash"
    _write_contract(omnidash, {"dod-ac3": ["AC3"]})

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "verified"
    assert result.contract_exists is True


def test_sweep_still_fails_when_no_repository_carries_a_contract(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    omnidash = tmp_path / "omnidash"
    (omnimarket / "contracts").mkdir(parents=True)
    (omnidash / "contracts").mkdir(parents=True)

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "failed"
    assert result.contract_exists is False
