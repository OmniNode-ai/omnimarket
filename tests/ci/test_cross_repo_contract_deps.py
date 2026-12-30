# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cross-repo contract dependency validation (OMN-10908).

The ``node_delegate_skill_orchestrator`` contract declares
``cross_repo_dependencies`` against ``omnibase_infra/node_delegation_orchestrator``.
If omnibase_infra renames a delegation topic, this gate must fail so the drift is
caught before it reaches the runtime.

Resolution strategy:
- the omnimarket contract is resolved from the installed ``omnimarket`` package
  (cwd-independent);
- each cross-repo contract is resolved from ``$OMNI_HOME/<repo>/src/<repo>/nodes/<node>/contract.yaml``.

If ``OMNI_HOME`` is unset or not a directory the test skips with a clear message
(local unit runs). In CI ``OMNI_HOME`` is set to the canonical clone root, so a
missing referenced contract is a hard failure.

On a lab unit whose ``OMNI_HOME`` holds no clone of a referenced repository, the
topic test skips as NOT RUN HERE and names the clone. Hosted jobs are not lab
units, so there the missing contract still fails.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

_OMNI_HOME_RAW = os.environ.get("OMNI_HOME", "")
_OMNI_HOME = Path(_OMNI_HOME_RAW) if _OMNI_HOME_RAW else None
_SAFE_CONTRACT_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")
# The lab-work handler sets this on every unit it runs; hosted jobs do not have it.
_LAB_UNIT_ENV = "LAB_WORK_UNIT_ID"


def _omnimarket_package_root() -> Path:
    spec = importlib.util.find_spec("omnimarket")
    assert spec is not None, "omnimarket package spec not found"
    assert spec.origin is not None, "omnimarket package origin not found"
    return Path(spec.origin).parent


def _delegate_skill_contract() -> dict[str, object]:
    contract_path = (
        _omnimarket_package_root()
        / "nodes"
        / "node_delegate_skill_orchestrator"
        / "contract.yaml"
    )
    assert contract_path.exists(), (
        f"delegate skill orchestrator contract not found at {contract_path}"
    )
    loaded: dict[str, object] = yaml.safe_load(contract_path.read_text())
    return loaded


def _safe_contract_segment(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name} must be a non-empty string")
    if Path(value).is_absolute():
        raise ValueError(f"{field_name} must be relative: {value!r}")
    if "/" in value or "\\" in value:
        raise ValueError(f"{field_name} must not contain path separators: {value!r}")
    if value in {".", ".."} or ".." in Path(value).parts:
        raise ValueError(f"{field_name} must not contain parent refs: {value!r}")
    if not _SAFE_CONTRACT_SEGMENT.fullmatch(value):
        raise ValueError(
            f"{field_name} must match letters/numbers/underscore/hyphen: {value!r}"
        )
    return value


def _cross_repo_contract_path(repo: str, node: str) -> Path:
    assert _OMNI_HOME is not None
    repo = _safe_contract_segment(repo, "repo")
    node = _safe_contract_segment(node, "node")
    return _OMNI_HOME / repo / "src" / repo / "nodes" / node / "contract.yaml"


def _skip_if_lab_unit_has_no_clone(repo: str) -> None:
    assert _OMNI_HOME is not None
    repo = _safe_contract_segment(repo, "repo")
    if os.environ.get(_LAB_UNIT_ENV) and not (_OMNI_HOME / repo).is_dir():
        pytest.skip(f"NOT RUN HERE: this lab unit has no clone of {repo}")


@pytest.mark.unit
def test_not_run_here_names_the_clone_a_lab_unit_lacks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_OMNI_HOME", tmp_path)
    monkeypatch.setenv(_LAB_UNIT_ENV, "lw-test")
    with pytest.raises(pytest.skip.Exception) as skipped:
        _skip_if_lab_unit_has_no_clone("omnimarket")
    assert str(skipped.value) == (
        "NOT RUN HERE: this lab unit has no clone of omnimarket"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lab_unit", "clone_present"), [(None, False), ("", False), ("lw-test", True)]
)
def test_not_run_here_is_not_said_off_a_lab_unit_or_with_the_clone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lab_unit: str | None,
    clone_present: bool,
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_OMNI_HOME", tmp_path)
    if lab_unit is None:
        monkeypatch.delenv(_LAB_UNIT_ENV, raising=False)
    else:
        monkeypatch.setenv(_LAB_UNIT_ENV, lab_unit)
    if clone_present:
        (tmp_path / "omnimarket").mkdir()
    try:
        _skip_if_lab_unit_has_no_clone("omnimarket")
    except pytest.skip.Exception:
        raise AssertionError("skipped a test that must run") from None


@pytest.mark.unit
def test_cross_repo_contract_path_accepts_safe_segments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_OMNI_HOME", tmp_path)
    assert _cross_repo_contract_path("omnibase_infra", "node-delegation_1") == (
        tmp_path
        / "omnibase_infra"
        / "src"
        / "omnibase_infra"
        / "nodes"
        / "node-delegation_1"
        / "contract.yaml"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("repo", "node"),
    [
        ("/evil", "node_ok"),
        ("omnibase_infra", "/evil"),
        ("../omnibase_infra", "node_ok"),
        ("omnibase_infra", "../node"),
        ("omni/infra", "node_ok"),
        ("omnibase_infra", "node\\evil"),
        ("omnibase.infra", "node_ok"),
        ("omnibase_infra", "node.delegation"),
    ],
)
def test_cross_repo_contract_path_rejects_unsafe_segments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: str, node: str
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_OMNI_HOME", tmp_path)
    with pytest.raises(ValueError, match=r"must"):
        _cross_repo_contract_path(repo, node)


@pytest.mark.integration
@pytest.mark.skipif(
    _OMNI_HOME is None or not _OMNI_HOME.is_dir(),
    reason="OMNI_HOME is not set or not a directory — local unit run; required in CI",
)
def test_cross_repo_dependencies_declared() -> None:
    contract = _delegate_skill_contract()
    deps = contract.get("cross_repo_dependencies", [])
    assert isinstance(deps, list), "cross_repo_dependencies must be a list"
    assert deps, "delegate skill contract must declare cross_repo_dependencies"


@pytest.mark.integration
@pytest.mark.skipif(
    _OMNI_HOME is None or not _OMNI_HOME.is_dir(),
    reason="OMNI_HOME is not set or not a directory — local unit run; required in CI",
)
def test_cross_repo_dependency_topics_resolve_in_referenced_contracts() -> None:
    contract = _delegate_skill_contract()
    deps = contract.get("cross_repo_dependencies", [])
    assert isinstance(deps, list)

    for dep in deps:
        assert isinstance(dep, dict)
        repo = dep["repo"]
        node = dep["node"]
        ref_path = _cross_repo_contract_path(repo, node)
        _skip_if_lab_unit_has_no_clone(repo)
        assert ref_path.exists(), (
            f"cross-repo dependency {repo}/{node} contract not found at {ref_path}"
        )

        ref_contract = yaml.safe_load(ref_path.read_text())
        contract_hash = hashlib.sha256(ref_path.read_bytes()).hexdigest()[:12]
        ref_event_bus = ref_contract["event_bus"]
        ref_subscribe = set(ref_event_bus["subscribe_topics"])
        ref_publish = set(ref_event_bus["publish_topics"])
        ref_all = ref_subscribe | ref_publish

        for topic in dep.get("required_topics", []):
            assert topic in ref_all, (
                f"cross-repo required topic {topic!r} not declared in "
                f"{repo}/{node} contract event_bus topics "
                f"(path={ref_path}, sha256[:12]={contract_hash})"
            )
        for topic in dep.get("terminal_events", []):
            assert topic in ref_publish, (
                f"cross-repo terminal event {topic!r} not declared in "
                f"{repo}/{node} contract publish_topics "
                f"(path={ref_path}, sha256[:12]={contract_hash})"
            )
