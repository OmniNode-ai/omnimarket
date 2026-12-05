"""The DoD sweep reads a ticket's contract from every repository that carries one (OMN-26955).

A ticket's criteria can be bound across several repositories: OMN-25104's
omnimarket contract binds AC1, AC2 and AC5 and its omnidash contract binds AC3
and AC6. A sweep that reads only one repository's contract sees half the
bindings. These cases pin the extra roots (AC1), the OMNI_HOME search (AC2) and
the unchanged single-root default (AC3).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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
    tmp_path: Path,
    primary: Path,
    others: tuple[Path, ...] = (),
    *,
    registry: bool = False,
) -> ModelDodSweepOrchestratorResult:
    fields: dict[str, object] = {
        "scope": _TICKET,
        "contract_root": str(primary),
        "evidence_root": str(tmp_path / "evidence"),
        "enabled_checks": ("contract_exists", "receipt_exists"),
    }
    if others:
        fields["contract_roots"] = tuple(str(p) for p in others)
    if registry:
        fields["registry_contract_roots"] = True
    return HandlerDodSweepOrchestrator().handle(
        ModelDodSweepOrchestratorRequest(**fields)
    )


def _details(result: ModelDodSweepOrchestratorResult) -> dict[str, dict[str, str]]:
    receipt = json.loads(Path(result.receipt_path).read_text(encoding="utf-8"))
    return {c["id"]: c["details"] for c in receipt["checks"]}


# AC1: extra contract roots


def test_ac1_sweep_merges_bindings_of_both_repository_contracts(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    omnidash = tmp_path / "omnidash"
    _write_contract(omnimarket, {"dod-ac1": ["AC1"], "dod-ac2": ["AC2", "AC5"]})
    _write_contract(omnidash, {"dod-ac3": ["AC3"], "dod-ac6": ["AC6"]})

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "verified"
    by_id = _details(result)
    assert by_id["receipt_exists"]["contract_count"] == "2"
    assert by_id["receipt_exists"]["dod_evidence_count"] == "4"
    assert by_id["receipt_exists"]["bound_acs"] == "AC1,AC2,AC3,AC5,AC6"
    paths = by_id["contract_exists"]["paths"]
    assert str(omnimarket / "contracts" / f"{_TICKET}.yaml") in paths
    assert str(omnidash / "contracts" / f"{_TICKET}.yaml") in paths


def test_ac1_sweep_finds_contract_only_the_second_repository_carries(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    (omnimarket / "contracts").mkdir(parents=True)
    omnidash = tmp_path / "omnidash"
    _write_contract(omnidash, {"dod-ac3": ["AC3"]})

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "verified"
    assert result.contract_exists is True


def test_ac1_result_names_the_contract_the_second_repository_carries(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    (omnimarket / "contracts").mkdir(parents=True)
    omnidash = tmp_path / "omnidash"
    _write_contract(omnidash, {"dod-ac3": ["AC3"]})

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    expected = omnidash / "contracts" / f"{_TICKET}.yaml"
    assert Path(result.contract_path).resolve() == expected.resolve()
    assert Path(result.contract_path).is_file()


def test_ac1_sweep_still_fails_when_no_repository_carries_a_contract(
    tmp_path: Path,
) -> None:
    omnimarket = tmp_path / "omnimarket"
    omnidash = tmp_path / "omnidash"
    (omnimarket / "contracts").mkdir(parents=True)
    (omnidash / "contracts").mkdir(parents=True)

    result = _sweep(tmp_path, omnimarket, (omnidash,))

    assert result.status == "failed"
    assert result.contract_exists is False


# AC2: the OMNI_HOME search


def test_ac2_registry_search_reads_every_repository_carrying_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    primary = tmp_path / "primary"
    (primary / "contracts").mkdir(parents=True)
    _write_contract(home / "omnimarket", {"dod-ac1": ["AC1"]})
    _write_contract(home / "omnidash", {"dod-ac3": ["AC3"]})
    (home / "omniclaude" / "contracts").mkdir(parents=True)
    monkeypatch.setenv("OMNI_HOME", str(home))

    result = _sweep(tmp_path, primary, registry=True)

    assert result.status == "verified"
    by_id = _details(result)
    assert by_id["receipt_exists"]["contract_count"] == "2"
    assert by_id["receipt_exists"]["bound_acs"] == "AC1,AC3"
    assert "omniclaude" not in by_id["contract_exists"]["paths"]


def test_ac2_registry_search_counts_the_primary_repository_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _write_contract(home / "omnimarket", {"dod-ac1": ["AC1"]})
    _write_contract(home / "omnidash", {"dod-ac3": ["AC3"]})
    monkeypatch.setenv("OMNI_HOME", str(home))

    result = _sweep(tmp_path, home / "omnimarket", registry=True)

    by_id = _details(result)
    assert by_id["receipt_exists"]["contract_count"] == "2"
    assert by_id["receipt_exists"]["dod_evidence_count"] == "2"


def test_ac2_registry_search_without_omni_home_reads_only_the_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary = tmp_path / "primary"
    _write_contract(primary, {"dod-ac1": ["AC1"]})
    monkeypatch.delenv("OMNI_HOME", raising=False)

    result = _sweep(tmp_path, primary, registry=True)

    assert result.status == "verified"
    assert _details(result)["receipt_exists"]["contract_count"] == "1"


# AC3: the default reads one root


def test_ac3_default_ignores_other_repositories_under_omni_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    primary = tmp_path / "primary"
    (primary / "contracts").mkdir(parents=True)
    _write_contract(home / "omnidash", {"dod-ac3": ["AC3"]})
    monkeypatch.setenv("OMNI_HOME", str(home))

    result = _sweep(tmp_path, primary)

    assert result.status == "failed"
    assert result.contract_exists is False


def test_ac3_both_options_off_ignore_other_repositories_under_omni_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    primary = tmp_path / "primary"
    (primary / "contracts").mkdir(parents=True)
    _write_contract(home / "omnidash", {"dod-ac3": ["AC3"]})
    monkeypatch.setenv("OMNI_HOME", str(home))

    result = HandlerDodSweepOrchestrator().handle(
        ModelDodSweepOrchestratorRequest(
            scope=_TICKET,
            contract_root=str(primary),
            evidence_root=str(tmp_path / "evidence"),
            enabled_checks=("contract_exists", "receipt_exists"),
            contract_roots=(),
            registry_contract_roots=False,
        )
    )

    assert result.status == "failed"
    assert result.contract_exists is False
