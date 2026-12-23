# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A passing check result of the ticket verifier names the test commands it ran."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit


def _item(*checks: tuple[str, str]) -> dict[str, object]:
    return {
        "id": "dod-1",
        "description": "tests",
        "checks": [{"check_type": t, "check_value": v} for t, v in checks],
    }


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ok: bool, item: object):  # type: ignore[no-untyped-def]
    collector = EvidenceCollector()

    def ran(*_args: object, **_kwargs: object) -> tuple[bool, str]:
        return ok, "ran"

    monkeypatch.setattr(collector, "_run_command_check", ran)
    return collector._check_evidence_item(item, "OMN-1", tmp_path / "c.yaml")  # type: ignore[arg-type]


def test_passing_result_names_the_test_commands_it_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        True,
        _item(
            ("test_passes", "uv run pytest tests/test_a.py -q"),
            ("command", "uv run pytest tests/test_b.py -q"),
            ("command", "grep -c x README.md"),
        ),
    )
    assert result.status is EnumEvidenceCheckStatus.VERIFIED
    assert result.test_commands == (
        "uv run pytest tests/test_a.py -q",
        "uv run pytest tests/test_b.py -q",
    )
    assert result.model_dump(mode="json")["test_commands"] == list(result.test_commands)


def test_failing_result_names_no_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        False,
        _item(("test_passes", "uv run pytest tests/test_a.py -q")),
    )
    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert result.test_commands == ()
    assert "test_commands" not in result.model_dump(mode="json")
