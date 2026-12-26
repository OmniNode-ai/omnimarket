# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-8474: a pytest run that executed no test is not a verified command check.

pytest exits 0 when every selected test is skipped, so the exit status alone
reports a green for a run that proved nothing. Every case below runs a real
pytest process through ``EvidenceCollector``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

_SUITE = """\
import pytest


@pytest.mark.skip(reason="no database here")
def test_skipped():
    raise AssertionError


def test_passes():
    pass


@pytest.mark.xfail(reason="known")
def test_xfails():
    raise AssertionError
"""

_PYTEST = f"{sys.executable} -m pytest -p no:cacheprovider test_suite.py"


def _collect(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    check_value: str,
    check_type: str = "command",
) -> ModelEvidenceCheckResult:
    monkeypatch.setenv("OMNI_HOME", str(root))
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    (root / "test_suite.py").write_text(_SUITE, encoding="utf-8")
    (root / "run_tests.sh").write_text(
        f'{_PYTEST} -q -k "test_skipped"\n', encoding="utf-8"
    )
    contract = root / "OMN-8474.yaml"
    contract.write_text(
        yaml.dump(
            {
                "schema_version": "1.0.0",
                "ticket_id": "OMN-8474",
                "dod_evidence": [
                    {
                        "id": "dod-8474-case",
                        "description": "One pytest command check.",
                        "checks": [
                            {
                                "check_type": check_type,
                                "check_value": check_value,
                                "cwd": "${OMNI_HOME}",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    results = EvidenceCollector().collect("OMN-8474", contract_path=str(contract))
    assert len(results) == 1
    return results[0]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("check_type", "check_value"),
    [
        pytest.param("command", f'{_PYTEST} -k "test_skipped"', id="default"),
        pytest.param("command", f'{_PYTEST} -q -k "test_skipped"', id="quiet"),
        pytest.param("command", f'{_PYTEST} -qq -k "test_skipped"', id="very-quiet"),
        pytest.param("command", f'{_PYTEST} -v -k "test_skipped"', id="verbose"),
        pytest.param(
            "command", f'{_PYTEST} -q -k "test_skipped" | tail -1', id="piped"
        ),
        pytest.param("test_passes", "bash run_tests.sh", id="wrapper-script"),
    ],
)
def test_dod_verify_no_test_executed_is_not_verified(
    check_type: str,
    check_value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _collect(tmp_path, monkeypatch, check_value, check_type)

    assert result.status == EnumEvidenceCheckStatus.FAILED, result.message
    assert "NO_TEST_EXECUTED" in (result.message or "")


@pytest.mark.unit
@pytest.mark.parametrize(
    "check_value",
    [
        pytest.param(f"{_PYTEST} -q", id="passed-beside-skipped"),
        pytest.param(f"{_PYTEST} -qq", id="passed-beside-skipped-very-quiet"),
        pytest.param(f'{_PYTEST} -q -k "test_xfails"', id="xfail-ran"),
        pytest.param(
            f'{_PYTEST} -q -k "test_skipped" && {_PYTEST} -q -k "test_passes"',
            id="second-run-executed",
        ),
        pytest.param(f"{_PYTEST} --collect-only -q", id="collect-only"),
        pytest.param("echo 'pytest: 1 skipped by design'", id="not-a-summary"),
    ],
)
def test_a_run_that_executed_a_test_stays_verified(
    check_value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _collect(tmp_path, monkeypatch, check_value)

    assert result.status == EnumEvidenceCheckStatus.VERIFIED, result.message
