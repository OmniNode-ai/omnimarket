# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verifier's per-check ceiling is the store's ``dod_verify_check_limits`` record (OMN-25856, AC28).

The environment value is what the store read replaces: it stands only while the store gives no ceiling.
Exemplar followed: test_gate_limits_omn28340.py (real collector, real subprocesses, the suite's limits store).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import dispatch_budget
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.helpers.operating_limits import LimitsStore
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

RECORD = "dod_verify_check_limits"
TICKET = "OMN-25856"
# The audience the Done write runs the verifier with.
HOSTED = EnumDodVerifyExecutionAudience.HOSTED
ENV = "DOD_VERIFY_CHECK_TIMEOUT_S"


def _contract(tmp_path: Path, *commands: str) -> str:
    path = tmp_path / f"{TICKET}.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "ticket_id": TICKET,
                "is_seam_ticket": False,
                "interface_change": False,
                "dod_evidence": [
                    {
                        "id": f"item-{index}",
                        "description": f"item {index}",
                        "checks": [{"check_type": "command", "check_value": command}],
                    }
                    for index, command in enumerate(commands)
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def _run(collector: EvidenceCollector, contract: str) -> list[ModelEvidenceCheckResult]:
    return collector.collect(TICKET, contract, execution_audience=HOSTED)


def _killed(result: ModelEvidenceCheckResult) -> bool:
    return (
        result.status is EnumEvidenceCheckStatus.SKIPPED
        and result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")


def test_stored_ceiling_replaces_the_environment_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operating_limits_store: LimitsStore,
) -> None:
    """A check that outlives the environment value and not the stored one reaches its verdict."""
    monkeypatch.setenv(ENV, "1")
    operating_limits_store.records[RECORD] = {"check_timeout_s": 30}
    marker = tmp_path / "ran"

    [result] = _run(
        EvidenceCollector(), _contract(tmp_path, f"sleep 2 && touch {marker}")
    )

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert marker.exists()


def test_stored_ceiling_is_read_at_each_run_and_named_when_it_kills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operating_limits_store: LimitsStore,
) -> None:
    monkeypatch.setenv(ENV, "300")
    contract = _contract(tmp_path, "sleep 2")
    collector = EvidenceCollector()

    operating_limits_store.records[RECORD] = {"check_timeout_s": 1}
    [killed] = _run(collector, contract)
    operating_limits_store.records[RECORD] = {"check_timeout_s": 30}
    [passed] = _run(collector, contract)

    assert _killed(killed), killed.message
    assert RECORD in str(killed.message)
    assert passed.status is EnumEvidenceCheckStatus.VERIFIED, passed.message


@pytest.mark.parametrize(
    "record",
    [
        None,
        ConnectionError("down"),
        {"check_timeout_s": 0},
        {"another_key": 30},
    ],
    ids=["absent", "unanswered", "zero", "wrong-key"],
)
def test_no_stored_ceiling_leaves_the_environment_value(
    record: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operating_limits_store: LimitsStore,
) -> None:
    monkeypatch.setenv(ENV, "1")
    operating_limits_store.records[RECORD] = record

    [result] = _run(EvidenceCollector(), _contract(tmp_path, "sleep 3"))

    assert _killed(result), result.message
    assert ENV in str(result.message)


class _CountingStore(LimitsStore):
    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.reads.append(overlay_id)
        return await super().read_current(overlay_id)


def test_stored_ceiling_is_read_once_in_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _CountingStore()
    store.records[RECORD] = {"check_timeout_s": 30}
    monkeypatch.setattr(
        "omnimarket.handlers.operating_limits._process_store", lambda **_: store
    )

    results = _run(EvidenceCollector(), _contract(tmp_path, "true", "echo two"))

    assert [r.status for r in results] == [EnumEvidenceCheckStatus.VERIFIED] * 2
    assert store.reads.count(RECORD) == 1


def test_stored_ceiling_stays_inside_the_declared_start_budget(
    tmp_path: Path, operating_limits_store: LimitsStore
) -> None:
    operating_limits_store.records[RECORD] = {"check_timeout_s": 300}
    marker = tmp_path / "ran"
    started = time.monotonic()

    with dispatch_budget(2):
        [result] = _run(
            EvidenceCollector(), _contract(tmp_path, f"sleep 20 && touch {marker}")
        )

    assert result.status is not EnumEvidenceCheckStatus.VERIFIED
    assert time.monotonic() - started < 15
    assert not marker.exists()


async def test_stored_ceiling_is_settable_and_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One ``onex settings set`` of the record is what the collector then enforces."""
    handler, _bus, loop = build({})
    value: dict[str, Any] = {"check_timeout_s": 30}
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": RECORD, "key": "document", "value": value, "actor": ACTOR}
        )
    )
    monkeypatch.setattr(
        "omnimarket.handlers.operating_limits._process_store", lambda **_: loop
    )
    monkeypatch.setenv(ENV, "1")

    [result] = _run(EvidenceCollector(), _contract(tmp_path, "sleep 2"))

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
