# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC21: a check whose first tool the running verifier lacks is refused.

The hosted verifier that judges a Done write has no docker, while the closer's
host does. A hosted-scoped docker check therefore passed the local gate and was
refused at the Done write. Authoring and the local gate now refuse it first,
naming the tool.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    VERIFIER_HOST_TOOLS,
    contract_prerequisite,
    needs_base_contract,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_TICKET = "OMN-25856"
_DOCKER = "docker run --rm alpine true"


def _item(check: str, **extra: object) -> dict[str, object]:
    return {
        "id": "dod-ac1",
        "binds_ac": ["AC1"],
        "checks": [{"check_type": "command", "check_value": check}],
        **extra,
    }


def _contract(*items: dict[str, object]) -> str:
    return yaml.safe_dump(
        {
            "ticket_id": _TICKET,
            "requirements": [{"acceptance": [{"id": "AC1", "statement": "smoke"}]}],
            "dod_evidence": list(items),
        }
    )


def test_verifier_tool_set_no_longer_lists_docker() -> None:
    assert "docker" not in VERIFIER_HOST_TOOLS
    assert "onex" in VERIFIER_HOST_TOOLS


@pytest.mark.parametrize(
    "check", [_DOCKER, f"MODE=x {_DOCKER}", "docker compose config -q"]
)
def test_verifier_tool_set_refuses_at_authoring_naming_the_tool(check: str) -> None:
    failure = contract_prerequisite(_TICKET, _contract(_item(check)))
    assert failure is not None
    assert "VERIFIER_TOOL_NOT_AVAILABLE" in failure
    assert "'docker'" in failure
    assert "dod-ac1" in failure


def test_verifier_tool_set_accepts_a_local_gate_item_that_needs_docker() -> None:
    local = _item(
        _DOCKER, id="dod-integration-proof", execution_scope="local_done_gate"
    )
    del local["binds_ac"]
    text = _contract(_item("true"), local)
    assert contract_prerequisite(_TICKET, text) is None


def test_verifier_tool_set_leaves_a_carried_item_alone() -> None:
    carried = _item(_DOCKER, id="dod-old")
    base = _contract(carried)
    head = _contract(carried, _item("true", id="dod-new"))
    assert needs_base_contract(head)
    assert contract_prerequisite(_TICKET, head, base_text=base) is None


def _collect(
    tmp_path: Path,
    item: dict[str, object],
    audience: EnumDodVerifyExecutionAudience,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[EnumEvidenceCheckStatus, str]]:
    path = tmp_path / f"{_TICKET}.yaml"
    path.write_text(_contract(item))
    monkeypatch.setenv("DOD_VERIFY_REFRESH_PRODUCT_CLONE", "0")
    results = EvidenceCollector()._execute_item(
        item, _TICKET, path, 0, audience, None, None
    )
    return [(r.status, r.message or "") for r in results]


def test_verifier_tool_set_refused_by_the_local_gate_without_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    item = _item(f"docker version; touch {marker}")
    [(status, message)] = _collect(
        tmp_path, item, EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE, monkeypatch
    )
    assert status is EnumEvidenceCheckStatus.FAILED
    assert "VERIFIER_TOOL_NOT_AVAILABLE" in message
    assert "'docker'" in message
    assert not marker.exists()


def test_verifier_tool_set_failed_command_message_ends_with_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = "echo gh-api-said-no >&2; exit 1"
    results = _collect(
        tmp_path, _item(command), EnumDodVerifyExecutionAudience.HOSTED, monkeypatch
    )
    status, message = results[0]
    assert status is EnumEvidenceCheckStatus.FAILED
    assert "gh-api-said-no" in message
    assert message.endswith(f"failing command: {command}")
