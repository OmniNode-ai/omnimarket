# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25901 AC6: a registry entry linked to its declared sibling checkout."""

from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
    _repo_contract_subject,
)
from omnimarket.nodes.node_dod_verify.services.product_clone import product_clone_dir

pytestmark = pytest.mark.unit


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    registry = tmp_path / "base" / "registry"
    registry.mkdir(parents=True)
    sibling = tmp_path / "base" / "product"
    (sibling / "src").mkdir(parents=True)
    (sibling / "src" / "module.py").write_text("")
    monkeypatch.setenv("OMNI_HOME", str(registry))
    monkeypatch.delenv("CONTRACT_REPO_DIR", raising=False)
    monkeypatch.delenv("REPO", raising=False)
    return registry, sibling


def _collector() -> EvidenceCollector:
    collector = EvidenceCollector()
    collector.contract_subject = _repo_contract_subject(
        "Example/product", "a" * 40, "OMN-TEST"
    )
    return collector


@pytest.mark.parametrize("target", ["absolute", "../product"])
def test_declared_sibling_link_resolves_to_the_sibling(
    layout: tuple[Path, Path], target: str
) -> None:
    registry, sibling = layout
    (registry / "product").symlink_to(
        sibling if target == "absolute" else Path(target), target_is_directory=True
    )
    assert product_clone_dir(str(registry), "Example/product") == sibling


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        (None, ""),
        (".", ""),
        ("src", "src"),
        ("${OMNI_HOME}/product", ""),
        ("${OMNI_HOME}/product/src", "src"),
    ],
)
def test_checks_run_in_the_declared_sibling(
    layout: tuple[Path, Path], cwd: str | None, expected: str
) -> None:
    registry, sibling = layout
    (registry / "product").symlink_to(sibling, target_is_directory=True)
    check = {} if cwd is None else {"cwd": cwd}
    resolved, error, _ = _collector()._resolve_check_cwd(check, "OMN-TEST", None)
    assert error is None
    assert resolved == str(sibling / expected)


@pytest.mark.parametrize("path", ["src/module.py", "src/*.py"])
def test_file_check_reads_the_declared_sibling(
    layout: tuple[Path, Path], path: str
) -> None:
    registry, sibling = layout
    (registry / "product").symlink_to(sibling, target_is_directory=True)
    passed, detail = _collector()._run_file_exists_check({"path": path})
    assert passed, detail


@pytest.mark.parametrize(
    "shape",
    [
        "outside",
        "other_name_beside_root",
        "inside_root",
        "below_sibling",
        "sibling_is_link",
        "dangling",
        "loop",
    ],
)
def test_link_to_any_other_place_stays_refused(
    layout: tuple[Path, Path], shape: str
) -> None:
    registry, sibling = layout
    elsewhere = registry.parent.parent / "elsewhere" / "product"
    elsewhere.mkdir(parents=True)
    other_name = registry.parent / "other"
    other_name.mkdir()
    (registry / "inner").mkdir()
    entry = registry / "product"
    targets = {
        "outside": elsewhere,
        "other_name_beside_root": other_name,
        "inside_root": registry / "inner",
        "below_sibling": sibling / "src",
        "sibling_is_link": sibling,
        "dangling": registry.parent / "absent",
        "loop": entry,
    }
    if shape == "sibling_is_link":
        sibling.rename(registry.parent / "moved")
        sibling.symlink_to(elsewhere, target_is_directory=True)
    entry.symlink_to(targets[shape], target_is_directory=True)

    assert product_clone_dir(str(registry), "Example/product") is None
    resolved, error, _ = _collector()._resolve_check_cwd({"cwd": "."}, "OMN-TEST", None)
    assert resolved is None
    assert error == "cwd cannot resolve the contract's product clone: product"


@pytest.mark.parametrize("cwd", ["..", "${OMNI_HOME}/../product", "${OMNI_HOME}/other"])
def test_declared_sibling_grants_no_other_path(
    layout: tuple[Path, Path], cwd: str
) -> None:
    registry, sibling = layout
    (registry / "product").symlink_to(sibling, target_is_directory=True)
    other = registry.parent / "other"
    other.mkdir()
    (registry / "other").symlink_to(other, target_is_directory=True)
    resolved, error, _ = _collector()._resolve_check_cwd({"cwd": cwd}, "OMN-TEST", None)
    assert resolved is None
    assert error is not None


def test_link_without_a_governing_repository_stays_outside_containment(
    layout: tuple[Path, Path],
) -> None:
    registry, sibling = layout
    (registry / "product").symlink_to(sibling, target_is_directory=True)
    resolved, error, _ = EvidenceCollector()._resolve_check_cwd(
        {"cwd": "${OMNI_HOME}/product"}, "OMN-TEST", None
    )
    assert resolved is None
    assert error is not None
    assert "escapes OMNI_HOME containment" in error
