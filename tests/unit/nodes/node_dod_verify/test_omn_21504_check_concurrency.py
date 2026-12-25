# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21504: a dispatch with more checks than fit serially still judges every one.

131 recorded 10 s checks against a 540 s budget need 1310 s one at a time. The
times here are scaled by 1/100. The number of items run at once is the node's
contract default, overridden by the settings store.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    START_BUDGET_ENV,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_TICKET_ID = "OMN-21504"
_CHECK_COUNT = 131
_CHECK_SECONDS = 0.1
_BUDGET_SECONDS = 5.4


class _Store:
    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.asked.append(overlay_id)
        return None if self.document is None else {"document": self.document}


class _Collector(EvidenceCollector):
    """The real collector, with each command replaced by its recorded duration."""

    def __init__(self) -> None:
        super().__init__()
        self.ran: list[str] = []
        self.ran_guard = threading.Lock()

    def _execute_command_check(
        self,
        cmd_str: str,
        run_cwd: str | None,
        run_env: dict[str, str] | None,
        timeout_s: float,
        interpreter_routed: bool,
    ) -> tuple[bool, str]:
        time.sleep(_CHECK_SECONDS)
        with self.ran_guard:
            self.ran.append(cmd_str)
        return True, "OK"


def _run(tmp_path: Path) -> tuple[ModelDodVerifyState, _Collector]:
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "ticket_id": _TICKET_ID,
                "dod_evidence": [
                    {
                        "id": f"dod-{n}",
                        "description": f"check {n}",
                        "checks": [
                            {
                                "check_type": "command",
                                "check_value": f"pytest tests/test_{n}.py",
                            }
                        ],
                    }
                    for n in range(_CHECK_COUNT)
                ],
            }
        )
    )
    collector = _Collector()

    class _Handler(HandlerDodVerify):
        def _make_collector(self) -> EvidenceCollector:
            return collector

    state = _Handler()._handle_typed(
        ModelDodVerifyStartCommand(
            ticket_id=_TICKET_ID,
            contract_path=str(contract),
            execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        )
    )
    return state, collector


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.delenv("DOD_VERIFY_CHECK_TIMEOUT_S", raising=False)
    monkeypatch.setenv(START_BUDGET_ENV, str(_BUDGET_SECONDS))


def test_131_recorded_checks_all_reach_a_verdict_inside_the_budget(
    tmp_path: Path,
) -> None:
    state, collector = _run(tmp_path)

    skipped = [c for c in state.checks if c.status is EnumEvidenceCheckStatus.SKIPPED]
    assert skipped == [], f"{len(skipped)} of {_CHECK_COUNT} checks were SKIPPED"
    assert state.budget_checks_not_run is None
    assert len(collector.ran) == _CHECK_COUNT
    assert [c.evidence_id for c in state.checks] == [
        f"dod-{n}" for n in range(_CHECK_COUNT)
    ]
    assert state.verified_count == _CHECK_COUNT
    assert state.status is EnumDodVerifyStatus.VERIFIED


def test_concurrency_of_one_in_the_store_leaves_checks_unrun(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Control: the store value is what decides, and one at a time cannot finish."""
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.customer_path_settings."
        "declared_store_from_inputs",
        lambda *_args: _Store({"check_concurrency": 1}),
    )

    state, collector = _run(tmp_path)

    assert state.budget_checks_not_run is not None
    assert len(collector.ran) < _CHECK_COUNT


def test_setting_comes_from_the_store_and_else_the_contract_default() -> None:
    from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
        load_check_concurrency,
    )

    stored = _Store({"check_concurrency": 7})
    path = (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_dod_verify/contract.yaml"
    )
    contract = yaml.safe_load(path.read_text())["check_execution"]

    assert load_check_concurrency(path, store=stored) == 7
    assert stored.asked == [contract["overlay_id"]]
    assert (
        load_check_concurrency(path, store=_Store(None))
        == contract["check_concurrency"]
    )
