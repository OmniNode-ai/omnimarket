# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local Done gate's three bounds are the store's ``dod_verify_gate_limits`` record (OMN-28340)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.helpers.operating_limits import GATE_LIMITS, LimitsStore

pytestmark = pytest.mark.unit

RECORD = "dod_verify_gate_limits"
TICKET = "OMN-28340"
GATE = EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
ENVIRONMENT = (
    "DOD_VERIFY_GATE_TICKET_READ_BOUND_S",
    "DOD_VERIFY_GATE_CLONE_FRESHNESS_BOUND_S",
    "DOD_VERIFY_GATE_ITEM_BOUND_S",
)


def _contract(tmp_path: Path, marker: Path) -> str:
    path = tmp_path / f"{TICKET}.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "ticket_id": TICKET,
                "is_seam_ticket": False,
                "interface_change": False,
                "dod_evidence": [
                    {
                        "id": "one",
                        "description": "one",
                        "checks": [
                            {
                                "check_type": "command",
                                "check_value": f"touch {marker}",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(path)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")


def test_gate_bounds_from_store_start_each_item_and_follow_the_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    operating_limits_store: LimitsStore,
) -> None:
    for name in ENVIRONMENT:
        monkeypatch.setenv(name, "999")
    contract = _contract(tmp_path, tmp_path / "ran")

    for bound in (41, 43):
        operating_limits_store.records[RECORD] = {
            **GATE_LIMITS,
            "item_bound_s": bound,
        }
        EvidenceCollector().collect(TICKET, contract, execution_audience=GATE)
        assert f"phase=item:one start bound={bound}s" in capsys.readouterr().err


def _without(key: str) -> dict[str, object]:
    return {k: v for k, v in GATE_LIMITS.items() if k != key}


@pytest.mark.parametrize(
    ("record", "named"),
    [
        (None, tuple(GATE_LIMITS)),
        (ConnectionError("down"), tuple(GATE_LIMITS)),
        (_without("item_bound_s"), ("item_bound_s",)),
        ({**GATE_LIMITS, "ticket_read_bound_s": 0}, ("ticket_read_bound_s",)),
    ],
    ids=["absent", "unanswered", "lacks-a-value", "zero"],
)
def test_gate_bounds_unread_runs_no_check_and_names_the_keys(
    record: object,
    named: tuple[str, ...],
    tmp_path: Path,
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = record
    marker = tmp_path / "ran"

    (result,) = EvidenceCollector().collect(
        TICKET, _contract(tmp_path, marker), execution_audience=GATE
    )

    assert not marker.exists()
    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert result.unverifiable_cause is EnumEvidenceUnverifiableCause.GATE_BOUNDS_UNREAD
    assert f"keys={','.join(sorted(named) if len(named) == 1 else named)}" in str(
        result.message
    )


def test_gate_bounds_unread_answers_unresolved_with_its_own_cause(
    tmp_path: Path, operating_limits_store: LimitsStore
) -> None:
    operating_limits_store.records[RECORD] = None
    marker = tmp_path / "ran"

    state: Any = HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            ticket_id=TICKET,
            correlation_id=uuid4(),
            execution_audience=GATE,
            contract_path=_contract(tmp_path, marker),
            dry_run=True,
        )
    )

    assert not marker.exists()
    assert state.status is EnumDodVerifyStatus.UNRESOLVED
    assert state.unresolved_cause is EnumDodVerifyUnresolvedCause.GATE_BOUNDS_UNREAD
    assert all(key in str(state.error_message) for key in GATE_LIMITS)


class _CollectorInACheckDirectory(EvidenceCollector):
    """A declared check ``cwd``, so the run reaches the clone freshness phase."""

    directory = ""

    def _resolve_check_cwd(self, *_a: Any) -> tuple[str | None, str | None, bool]:
        return self.directory, None, True


class _TicketReader:
    def read(self, ticket_id: str) -> None:
        return None


def test_gate_bounds_from_store_start_every_phase_kind_with_its_own_key(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = {
        "ticket_read_bound_s": 41,
        "clone_freshness_bound_s": 43,
        "item_bound_s": 47,
    }
    path = Path(_contract(tmp_path, tmp_path / "ran"))
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    contract["requirements"] = [
        {
            "id": "r",
            "statement": "s",
            "acceptance": [{"id": "AC1", "statement": "AC1: s"}],
        }
    ]
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")
    _CollectorInACheckDirectory.directory = str(tmp_path)

    _CollectorInACheckDirectory(ticket_reader=_TicketReader()).collect(
        TICKET, str(path), execution_audience=GATE
    )

    err = capsys.readouterr().err
    assert f"phase=ticket_read:{TICKET} start bound=41s" in err
    assert f"phase=clone_freshness:{tmp_path} start bound=43s" in err
    assert "phase=item:one start bound=47s" in err
