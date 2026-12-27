# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A passing check result names the test commands it ran, and the closer reads them from the state document."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    map_dod_checks,
)

pytestmark = pytest.mark.unit


def _collect(tmp_path: Path, check: dict[str, str]) -> dict[str, object]:
    path = tmp_path / "OMN-9999.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0.0",
                "ticket_id": "OMN-9999",
                "dod_evidence": [
                    {"id": "dod-001", "description": "one", "checks": [check]}
                ],
            }
        ),
        encoding="utf-8",
    )
    results = EvidenceCollector().collect("OMN-9999", contract_path=str(path))
    (result,) = [r for r in results if r.evidence_id == "dod-001"]
    return json.loads(result.model_dump_json())


def test_passing_command_check_names_its_command(tmp_path: Path) -> None:
    (tmp_path / "test_one.py").write_text(
        "def test_one() -> None:\n    assert True\n", encoding="utf-8"
    )
    command = f"cd {tmp_path} && python3 -m pytest test_one.py -q -p no:cacheprovider"
    item = _collect(tmp_path, {"check_type": "command", "check_value": command})
    assert item["status"] == EnumEvidenceCheckStatus.VERIFIED.value, item
    assert item["test_commands"] == [command]
    (mapped,) = map_dod_checks({"checks": [item]})[2]
    assert mapped.test_commands == (command,)
    assert mapped.proof_class == "behavior"


def test_failing_check_names_no_command(tmp_path: Path) -> None:
    item = _collect(tmp_path, {"check_type": "command", "check_value": "false"})
    assert item["status"] != EnumEvidenceCheckStatus.VERIFIED.value
    assert "test_commands" not in item


def test_completed_event_keeps_its_shape() -> None:
    """Consumers of the event forbid unknown fields, so the commands stay in the state document."""
    now = datetime.now(tz=UTC)
    state = ModelDodVerifyState(
        correlation_id=uuid4(),
        ticket_id="OMN-9999",
        status=EnumDodVerifyStatus.VERIFIED,
        started_at=now,
        completed_at=now,
        checks=[
            ModelEvidenceCheckResult(
                evidence_id="dod-001",
                description="one",
                status=EnumEvidenceCheckStatus.VERIFIED,
                test_commands=("uv run pytest tests/test_one.py",),
            )
        ],
    )
    event = HandlerDodVerify().make_completed_event(state)
    assert "test_commands" not in event.checks[0].model_dump(mode="json")
    assert state.checks[0].test_commands == ("uv run pytest tests/test_one.py",)
