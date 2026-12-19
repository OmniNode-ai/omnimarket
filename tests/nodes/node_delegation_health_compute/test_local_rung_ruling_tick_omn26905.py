# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905: a host tick runs the delegation-health node over the routing overlay and writes a ledger row when the local rung is not the ruled model.

RULING 2026-12-04T17:21:31Z ("Yes use it for real tasks") rules that ordinary local delegation is answered by the
settings store's ruled local model. The merged finding (local_rung_wrong_model) judged caller-read counts; nothing
ran it. The tick reads the routing overlay's local rungs and the ruled model, asks the node, and appends one STATUS row
whose actor is the tick's own unit. The known bad answer is the recorded Qwen3.8-27B rung; the known good one is the
same rung naming the ruled model.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthFindingKind,
    EnumDelegationHealthVerdict,
)
from omnimarket.nodes.node_delegation_health_compute.runtime_local_rung_ruling_tick import (
    ACTOR,
    EXIT_OK,
    EXIT_UNREADABLE,
    EXIT_WRONG_MODEL,
    judge,
    ledger_row,
    local_rungs,
    run_tick,
)

pytestmark = pytest.mark.unit

RULED = "Qwen4-35B-A3B"
OTHER = "Qwen3.8-27B"
NOW = datetime(2026, 12, 15, 10, 30, 0, tzinfo=UTC)


def _overlay(model: str, *, tier: str = "local") -> ModelDelegationRoutingOverlay:
    document: dict[str, Any] = {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {
            "backends": [
                {
                    "backend_id": "local-coder",
                    "provider": "local",
                    "tier": tier,
                    "endpoint_url": "http://127.0.0.1:8000/v1/chat/completions",
                    "model_name": model,
                }
            ]
        },
    }
    return ModelDelegationRoutingOverlay.model_validate(document)


def test_the_local_rungs_are_read_from_the_overlay() -> None:
    rungs = local_rungs(_overlay(OTHER))
    assert [(r.tier, r.backend_id, r.model) for r in rungs] == [
        ("local", "local-coder", OTHER)
    ]


def test_known_bad_routing_naming_another_model_is_refused() -> None:
    verdict = judge(_overlay(OTHER), RULED, NOW)
    assert verdict.verdict is EnumDelegationHealthVerdict.DEGRADED
    assert [f.kind for f in verdict.findings] == [
        EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL
    ]
    assert OTHER in verdict.findings[0].reason


def test_known_good_routing_naming_the_ruled_model_is_admitted() -> None:
    verdict = judge(_overlay(RULED), RULED, NOW)
    assert verdict.verdict is EnumDelegationHealthVerdict.OK
    assert verdict.findings == ()


def test_the_ledger_row_is_written_only_for_the_wrong_model() -> None:
    bad = ledger_row(judge(_overlay(OTHER), RULED, NOW), NOW, lane="q-rm1721-1010c")
    assert bad is not None
    cells = [c.strip() for c in bad.split(" | ")]
    assert cells[:2] == ["2026-12-15T10:30:00Z", "STATUS"]
    assert f"actor={ACTOR}" in cells
    assert "model=none" in cells
    assert "alarm=local_rung_wrong_model" in cells
    assert OTHER in cells[-1]
    assert ledger_row(judge(_overlay(RULED), RULED, NOW), NOW, lane="x") is None


def test_the_tick_appends_a_row_and_exits_nonzero_for_the_known_bad(
    tmp_path: Path,
) -> None:
    rows: list[str] = []
    code = run_tick(
        overlay=_overlay(OTHER),
        ruled_model=RULED,
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_WRONG_MODEL
    assert len(rows) == 1
    evidence = json.loads((tmp_path / "last-run.json").read_text())
    assert evidence["verdict"] == "DEGRADED"
    assert evidence["exit_code"] == EXIT_WRONG_MODEL


def test_the_tick_writes_no_row_and_exits_zero_for_the_known_good(
    tmp_path: Path,
) -> None:
    rows: list[str] = []
    code = run_tick(
        overlay=_overlay(RULED),
        ruled_model=RULED,
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_OK
    assert rows == []
    assert json.loads((tmp_path / "last-run.json").read_text())["verdict"] == "OK"


def test_an_overlay_with_no_local_rung_is_unreadable_never_ok(tmp_path: Path) -> None:
    empty = ModelDelegationRoutingOverlay.model_validate(
        {"schema_version": "delegation_routing_overlay.v1"}
    )
    rows: list[str] = []
    code = run_tick(
        overlay=empty,
        ruled_model=RULED,
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_UNREADABLE
    assert rows == []


def test_an_empty_ruled_model_is_unreadable_never_ok(tmp_path: Path) -> None:
    code = run_tick(
        overlay=_overlay(OTHER),
        ruled_model=" ",
        now=NOW,
        state_dir=tmp_path,
        append=[].append,
    )
    assert code == EXIT_UNREADABLE


def test_variant_named_spread_peer_does_not_fail_the_ruled_model() -> None:
    """A rung serving the ruled name plus a hyphen and a variant suffix is the ruled model."""
    verdict = judge(_overlay(f"{RULED}-FP8"), RULED, NOW)
    assert verdict.verdict is EnumDelegationHealthVerdict.OK
    assert verdict.findings == ()


@pytest.mark.parametrize("served", [f"{RULED}-", f"{RULED}x", f"x-{RULED}", OTHER])
def test_a_name_that_is_not_the_ruled_name_plus_a_variant_suffix_still_fails(
    served: str,
) -> None:
    verdict = judge(_overlay(served), RULED, NOW)
    assert [f.kind for f in verdict.findings] == [
        EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL
    ]
